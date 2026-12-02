"""Apply append-only human decisions to the fixed reading samples, preserving source bytes."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from . import compact_samples as samples
from . import corrections
from .correction_editor import render_editor

VERSION = "corrected-reading-v1"


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_dump(value).encode()).hexdigest()


def _bindings(report: dict):
    """Logical anchors survive rules changes; exact source and basis must still match."""
    processor = _digest({"compact": report["code_sha256"],
                         "adapter": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    for story in report["stories"]:
        scope = "scope_" + _digest([story["source"]["path"], "story"])
        for segment in story["segments"]:
            source = {**story["source"], **segment["source"]}
            automatic = {"text": samples.reading_text(segment), "kind": segment["kind"]}
            kinds = [segment["kind"]]
            if segment["kind"] in {"cue", "folded", "unknown"}:
                kinds = ["cue", "folded", "unknown"]
            target = {"target_id": "target_" + _digest([scope, segment["byte_start"], segment["byte_end"]]),
                      "scope_id": scope, "source": source,
                      "basis": {"processor_version": report["version"] + "/" + VERSION,
                                "code_sha256": processor, "value_sha256": _digest(automatic)},
                      "automatic": automatic, "editable": {"text": True, "kind": kinds}}
            yield {"target": target, "label": f'{story["label"]} · L{segment["line_start"]}',
                   "sample_label": story["label"],
                   "warnings": [w for w in story["warnings"] if w.startswith(f'第 {segment["line_start"]} 行：')],
                   "source_raw": segment["raw_text"]}, segment
    for field in report["fields"]:
        scope = "scope_" + _digest([field["source"]["path"], field["source"]["pointer"]])
        for group in ("text_blocks", "conditions", "metadata"):
            for item in field[group]:
                source = item["source"]
                text = item["value"] if group == "text_blocks" else _dump(item["value"])
                automatic = {"text": text, "kind": "text" if group == "text_blocks" else "condition" if group == "conditions" else "metadata"}
                target = {"target_id": "target_" + _digest([scope, source["pointer"]]),
                          "scope_id": scope, "source": deepcopy(source),
                          "basis": {"processor_version": report["version"] + "/" + VERSION,
                                    "code_sha256": processor, "value_sha256": _digest(automatic)},
                          "automatic": automatic,
                          "editable": {"text": group == "text_blocks", "kind": [automatic["kind"]]}}
                start = source["byte_start"] - field["source"]["byte_start"]
                end = source["byte_end"] - field["source"]["byte_start"]
                literal = field["raw_text"].encode()[start:end].decode()
                yield {"target": target, "label": f'{field["label"]} · {item["key"]} · {source["pointer"]}',
                       "sample_label": field["label"],
                       "source_raw": literal}, item


def describe_targets(report: dict) -> list[dict]:
    return [descriptor for descriptor, _ in _bindings(report)]


def assemble(db: str | Path, ledger: str | Path) -> tuple[dict, dict, list[dict], dict]:
    report = samples.build(db)
    bindings = list(_bindings(report))
    targets = [d["target"] for d, _ in bindings]
    if len({t["target_id"] for t in targets}) != len(targets):
        raise ValueError("校正目标不唯一")
    state = corrections.resolve(ledger, targets)
    descriptors = []
    for descriptor, item in bindings:
        target = descriptor["target"]
        decision = deepcopy(state["by_target"][target["target_id"]])
        decision["issues"] = list(dict.fromkeys(decision["issues"] + descriptor.get("warnings", [])))
        descriptors.append({**descriptor, "state": decision})
        if decision["status"] != "automatic":
            item["human_correction"] = {**deepcopy(decision), "automatic": target["automatic"]}
        if decision["status"] == "applied":
            changes = decision["changes"]
            if "text" in changes:
                item["display_override"] = changes["text"]
            if "kind" in changes:
                item["kind"] = changes["kind"]
    for story in report["stories"]:
        story["stats"]["automatic_reading_chars"] = story["stats"]["reading_chars"]
        story["stats"]["reading_chars"] = sum(len(samples.reading_text(s)) for s in story["segments"])
        story["stats"]["automatic_folded_lines"] = story["stats"]["folded_lines"]
        story["stats"]["folded_lines"] = sum(s["kind"] == "folded" for s in story["segments"])
    report["human_corrections"] = {
        "version": VERSION, "scope_states": state["scope_states"], "orphans": state["orphans"],
        "summary": {status: sum(d["state"]["status"] == status for d in descriptors)
                    for status in ("automatic", "applied", "withdrawn", "conflict", "needs_review")},
        "notice": "人工内容仅为展示修订或注记，不自动成为人物归属或已审核事实。原文、条件和原始标签保持不变。",
    }
    report_id = "report_" + _digest(report)
    report["report_id"] = report_id
    # Histories come from the same resolve snapshot; a later import cannot slip into this editor's package.
    records = {r["record_id"]: r for r in state["records"]}
    view = {"title": "人工校正 · 阅读稿小样本", "report_id": report_id, "targets": descriptors,
            "records": [records[key] for key in sorted(records)]}
    return report, view, targets, state


def build(db: str | Path, ledger: str | Path) -> dict:
    """Read-only corrected report; writing or registering is explicit in export_report."""
    return assemble(db, ledger)[0]


def export_report(db: str | Path, ledger: str | Path, output: str | Path) -> dict:
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"输出目录已存在：{output}")
    report, view, targets, state = assemble(db, ledger)
    # Filesystem failures must not register a nonexistent report or alter current baselines.
    registrations = [{"report_id": report["report_id"], "targets": targets,
                      "metadata": {"kind": "report", "label": "完整样本报告", "version": VERSION}}]
    for scope in sorted(state["scope_states"]):
        selected = [t for t in targets if t["scope_id"] == scope]
        sample_id = "sample_" + _digest([scope, state["scope_states"][scope]])
        registrations.append({"report_id": sample_id, "targets": selected,
                              "metadata": {"kind": "sample", "scope_id": scope, "version": VERSION}})
    manifest = {"report_id": report["report_id"], "scope_states": state["scope_states"],
                "samples": [{"report_id": r["report_id"], "scope_id": r["metadata"]["scope_id"]}
                            for r in registrations[1:]],
                "notice": "仅当导出命令成功返回才完成正式登记；输出存在不代表登记成功。当前状态以账本 status 查询为准。"}
    page = samples.render_html(report).replace('<main>', '<main><p><a href="editor.html">打开人工校正编辑器</a></p>', 1)
    files = {"samples.json": samples._json(report), "reading.md": samples.render_markdown(report),
             "comparison.html": page, "editor.html": render_editor(view),
             "corrections.json": samples._json({"schema_version": 1, "records": view["records"]}),
             "dependencies.json": samples._json(manifest)}
    output.mkdir(parents=True, exist_ok=False)
    for name, content in files.items():
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    # One locked transaction registers the entire group and checks the exact rendered snapshot.
    # On failure files remain for diagnosis, but the registry is unchanged and the command fails.
    corrections.register_reports(ledger, registrations, expected_scope_states=state["scope_states"])
    return {"output": str(output), "report_id": report["report_id"],
            "targets": len(targets), "summary": report["human_corrections"]["summary"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校正后小样本报告；原文库只读，校正登记于独立SQLite")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        print(samples._json(export_report(args.db, args.ledger, args.output)))
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
