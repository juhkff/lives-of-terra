"""Pinned story-corpus inspection and automatic exports, without evidence writes.

The inventory stored in snapshot.metadata_json is the completeness authority.
This module does not execute branches, resolve identities, or apply corrections.
Exports become complete only when manifest.json has been written successfully.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Sequence

from . import compact
from .compact_samples import COMMIT
from .raw import RawValidationError, STORY_PREFIX, _check_database, _identity, _relative_path


VERSION = "compact-corpus-v1"
NOTICE = ("自动剧情阅读输入，未叠加人工展示修订，非已审核事实。"
          "Decision/Predicate 仅保留原始顺序、属性与引用；未执行分支或解释作用域。"
          "显示名与资源标识不作人物归一；未知语法保留原文并标为待核。"
          "auxiliary_report 是辅助报告，不作剧情事实输入；其余文件仅标为剧情或相关文本。")
READING_CHARS_NOTE = ("stats.reading_chars 为核心转换文本字符数，不含对白署名前缀；"
                      "不是实际阅读稿长度，不表示 token 节约或语义质量。")
SOURCE_ROLE_POLICY = {"auxiliary_report_basenames": ["avg_segment_report.txt"],
                      "default": "story_or_related_text"}
REPRESENTATIVE_LIMIT = 3
_COMMAND = re.compile(r"^[ \t]*\[[ \t]*([A-Za-z_][A-Za-z0-9_]*)")
# Deliberately separate from compact's cursor parser: verify literal dialogue
# prefix boundaries, speaker and the ENTIRE unmodified body independently.
_VALUE = r'''(?:"[^"\\\r\n]*"|'[^'\\\r\n]*'|[A-Za-z0-9_.$#:+/\-]+)'''
_DIALOGUE = re.compile(
    r'''^[ \t]*\[[ \t]*name[ \t]*=[ \t]*(?:"([^"\\\r\n]*)"|'([^'\\\r\n]*)')'''
    + r"(?:[ \t]*,[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*=[ \t]*" + _VALUE + r")*[ \t]*\]",
    re.IGNORECASE,
)
_MULTILINE_DIALOGUE = re.compile(
    r"^[ \t]*\[[ \t]*multiline[ \t]*\([ \t]*"
    r"(?:(?:end|delay)[ \t]*=[ \t]*" + _VALUE + r"[ \t]*,[ \t]*)*"
    r'''name[ \t]*=[ \t]*(?:"([^"\\\r\n]*)"|'([^'\\\r\n]*)')'''
    r"(?:[ \t]*,[ \t]*(?:end|delay)[ \t]*=[ \t]*" + _VALUE + r")*[ \t]*\)[ \t]*\]",
    re.IGNORECASE | re.ASCII,
)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _bytes(value: object) -> bytes:
    return (_json(value) + "\n").encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RawValidationError(message)


def _unique(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        _require(key not in result, f"JSON 重复字段: {key}")
        result[key] = value
    return result


def _load(raw: bytes | str):
    return json.loads(raw, object_pairs_hook=_unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(
                          RawValidationError(f"JSON 非有限数值: {value}")))


def _physical(raw: bytes) -> list[tuple[int, int, int]]:
    """Independent LF/CRLF/CR byte walk; Unicode separators are body data."""
    spans = []
    start = cursor = 0
    while cursor < len(raw):
        value = raw[cursor]
        cursor += 1
        if value == 13:
            if cursor < len(raw) and raw[cursor] == 10:
                cursor += 1
        elif value != 10:
            continue
        spans.append((len(spans) + 1, start, cursor))
        start = cursor
    if start < len(raw):
        spans.append((len(spans) + 1, start, len(raw)))
    return spans


def _code() -> dict:
    return {name: _sha(Path(__file__).with_name(name).read_bytes())
            for name in ("compact.py", "compact_corpus.py", "compact_samples.py", "raw.py")}


def _source_role(path: str) -> str:
    # Explicit observed auxiliary filename only; resource strings prove no role.
    return ("auxiliary_report" if path.rsplit("/", 1)[-1] in
            SOURCE_ROLE_POLICY["auxiliary_report_basenames"] else "story_or_related_text")


@contextmanager
def _database(db: str | Path):
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _check_database(connection)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        yield connection


def _snapshot(connection: sqlite3.Connection) -> tuple[dict, dict]:
    rows = connection.execute("""SELECT snapshot_id, repo, source_commit, commit_date,
        data_version, inventory_sha256, metadata_json FROM snapshot WHERE source_commit=?""",
        (COMMIT,)).fetchall()
    _require(len(rows) == 1, "固定提交 snapshot 不存在或不唯一")
    sid, repo, commit, date, version, digest, text = rows[0]
    record = _load(text)
    _require(isinstance(record, dict), "snapshot metadata 必须为对象")
    _require(type(record.get("schema_version")) is int and record["schema_version"] == 1,
             "metadata schema_version 必须为 1")
    for field in ("repo", "commit", "commit_date", "data_version", "fetched_at"):
        value = record.get(field)
        _require(isinstance(value, str) and bool(value.strip()), f"metadata {field} 无效")
        value.encode("utf-8", errors="strict")
    _require(record["repo"] == record["repo"].strip(), "metadata repo 包含首尾空白")
    for field in ("commit_date", "fetched_at"):
        parsed = datetime.fromisoformat(record[field])
        _require(parsed.utcoffset() is not None, f"metadata {field} 缺少时区")
    normalized_repo = record["repo"].removesuffix("/").removesuffix(".git")
    _require((repo, commit, date, version) == (normalized_repo, record["commit"],
             record["commit_date"], record["data_version"]), "snapshot 与 metadata 来源不符")
    _require(sid == _identity("snapshot", repo, COMMIT), "snapshot stable ID 错误")
    entries = record.get("inventory")
    _require(isinstance(entries, list), "metadata inventory 必须为数组")
    _require(type(record.get("files")) is int and record["files"] == len(entries),
             "metadata inventory 数量错误")
    inventory = {}
    for entry in entries:
        _require(isinstance(entry, dict), "metadata inventory 条目必须为对象")
        path = _relative_path(entry.get("path"))
        _require(path not in inventory, f"metadata inventory 路径重复: {path}")
        _require(type(entry.get("size")) is int and entry["size"] >= 0,
                 f"metadata size 无效: {path}")
        _require(isinstance(entry.get("sha256"), str)
                 and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is not None,
                 f"metadata SHA256 无效: {path}")
        inventory[path] = {key: entry[key] for key in ("path", "size", "sha256")}
    _require(_sha(_json(sorted(inventory.values(), key=lambda e: e["path"])).encode()) == digest,
             "snapshot inventory SHA256 不符")
    vf = record.get("data_version_file")
    _require(isinstance(vf, dict), "metadata data_version_file 缺失")
    vp = _relative_path(vf.get("path"))
    content = vf.get("content")
    _require(isinstance(content, str) and bool(content.strip()), "metadata data_version_file 内容无效")
    _require(content.splitlines()[0].strip() == version, "metadata data_version 不符")
    vr = content.encode("utf-8")
    _require(inventory.get(vp) == {"path": vp, "size": len(vr), "sha256": _sha(vr)},
             "metadata data_version_file 与 inventory 不符")
    stories = {path: entry for path, entry in inventory.items()
               if path.startswith(STORY_PREFIX) and path.endswith(".txt")}
    _require(bool(stories), "inventory 没有剧情 txt")
    return {"snapshot_id": sid, "repo": repo, "commit": COMMIT, "commit_date": date,
            "data_version": version, "inventory_sha256": digest}, stories


def _selection(connection: sqlite3.Connection, snapshot: dict, inventory: dict,
               paths: Sequence[str] | None) -> list[str]:
    selected = sorted(inventory) if paths is None else sorted(set(paths))
    _require(bool(selected), "paths 不可为空")
    for path in selected:
        _relative_path(path)
        _require(path in inventory, f"路径不在剧情 inventory 中: {path}")
    stored = {row[0] for row in connection.execute(
        "SELECT path FROM source_file WHERE snapshot_id=? AND path GLOB ?",
        (snapshot["snapshot_id"], STORY_PREFIX + "*.txt"))}
    _require(stored <= set(inventory), "原文库包含 inventory 以外的剧情文件")
    missing = set(selected) - stored
    _require(not missing, f"原文库缺少剧情文件（不接受部分库冒充全量）: {sorted(missing)[:5]}")
    return selected


def _source(connection: sqlite3.Connection, snapshot: dict, entry: dict) -> tuple[dict, bytes, list]:
    path = entry["path"]
    rows = connection.execute("""SELECT file_id, sha256, size, raw_bytes, line_count
        FROM source_file WHERE snapshot_id=? AND path=?""",
        (snapshot["snapshot_id"], path)).fetchall()
    _require(len(rows) == 1, f"原文不存在或重复: {path}")
    file_id, digest, size, raw, count = rows[0]
    _require(isinstance(raw, bytes) and len(raw) == size == entry["size"]
             and digest == entry["sha256"] == _sha(raw), f"原文字节/SHA256/size 错误: {path}")
    _require(file_id == _identity("file", snapshot["snapshot_id"], path, digest),
             f"原文 stable file ID 错误: {path}")
    raw.decode("utf-8", errors="strict")
    physical = _physical(raw)
    indexed = connection.execute("""SELECT line_number, byte_start, byte_end FROM source_line
        WHERE file_id=? ORDER BY line_number""", (file_id,)).fetchall()
    _require(count == len(physical) and indexed == physical, f"原文物理行索引错误: {path}")
    source = {**snapshot, "file_id": file_id, "path": path, "sha256": digest,
              "size": size, "line_count": count, "source_role": _source_role(path)}
    return source, raw, physical


def _content(raw_text: str, number: int) -> tuple[str, str]:
    original = raw_text.removesuffix("\n").removesuffix("\r")
    return original, original.removeprefix("\ufeff") if number == 1 else original


def _classification(content: str, original: str, number: int, *, expand_body_commands: bool,
                    continued: compact._Reading | None) -> tuple[dict, str | None]:
    # Explicit rule reuse ONLY for syntax classification. Evidence/coverage,
    # source addressing and dialogue literal checks never use convert_story.
    try:
        kind, text, rule, attrs, speaker = continued if continued is not None else compact._convert_line(
            content, expand_body_commands=expand_body_commands)
        reason = None
    except compact._TagError as exc:
        kind, text, rule, attrs, speaker = "unknown", original, "unknown.preserve-line", {}, None
        reason = str(exc)
    expected = {"kind": kind, "text": text, "rule": rule, "attributes": attrs}
    if kind == "dialogue":
        prefix = _MULTILINE_DIALOGUE if rule == "dialogue.multiline-name" else _DIALOGUE
        match = prefix.match(content)
        _require(match is not None, f"对白独立 literal 前缀核对失败: {number}")
        literal = match[1] if match[1] is not None else match[2]
        _require(speaker == literal and text == content[match.end():],
                 f"对白署名或完整 literal body 不符: {number}")
        expected["speaker"] = literal
    return expected, reason


def _verify(result: dict, source: dict, raw: bytes, physical: list, *, addressed: bool) -> None:
    path = source["path"]
    _require(isinstance(result, dict) and result.get("version") == compact.VERSION,
             f"转换版本错误: {path}")
    segments = result.get("segments")
    _require(isinstance(segments, list) and len(segments) == len(physical),
             f"片段遗漏或重复: {path}")
    warnings = []
    rebuilt = bytearray()
    expand_body = source["source_role"] != "auxiliary_report"
    raw_lines = [raw[start:end].decode("utf-8") for _, start, end in physical]
    line_texts = [_content(text, n) for n, text in enumerate(raw_lines, 1)]
    continued = compact._continued_readings([content for _, content in line_texts]) if expand_body else {}
    for segment, (number, start, end), text, (original, content) in zip(segments, physical, raw_lines, line_texts):
        location = {"line_start": number, "line_end": number, "byte_start": start, "byte_end": end}
        _require(isinstance(segment, dict) and all(type(segment.get(k)) is int and segment[k] == v
                 for k, v in location.items()), f"片段物理位置错误: {path}:{number}")
        _require(segment.get("raw_text") == text, f"片段原文错误: {path}:{number}")
        rebuilt.extend(segment["raw_text"].encode("utf-8"))
        classified, reason = _classification(content, original, number,
                                             expand_body_commands=expand_body, continued=continued.get(number - 1))
        _require(all(segment.get(key) == value for key, value in classified.items()),
                 f"片段正文/分类/属性错误: {path}:{number}")
        allowed_keys = set(classified) | set(location) | {"raw_text"}
        if addressed:
            allowed_keys |= {"source", "review_status"}
        _require(set(segment) == allowed_keys, f"片段包含未约定字段或缺少字段: {path}:{number}")
        if classified["kind"] != "dialogue":
            _require("speaker" not in segment, f"非对白出现署名: {path}:{number}")
        if reason is not None:
            warnings.append(f"第 {number} 行：{reason}")
        if addressed:
            _require(segment.get("source") == {"file_id": source["file_id"], **location},
                     f"片段 source 定位错误: {path}:{number}")
            _require(segment.get("review_status") == ("needs_review" if reason else "unreviewed"),
                     f"片段待核状态错误: {path}:{number}")
        _require(not ({"display_override", "human_correction"} & segment.keys()),
                 f"自动输出混入人工展示修订: {path}:{number}")
    _require(bytes(rebuilt) == raw, f"片段无法逐片重建原文: {path}")
    expected_stats = {"source_lines": len(physical), "source_chars": len(raw.decode("utf-8")),
                      "reading_chars": sum(len(s["text"]) for s in segments),
                      "folded_lines": sum(s["kind"] == "folded" for s in segments),
                      "unknown_lines": sum(s["kind"] == "unknown" for s in segments)}
    _require(result.get("stats") == expected_stats and result.get("warnings") == warnings,
             f"转换 stats/warnings 错误: {path}")


def _command(raw_text: str, number: int) -> str:
    _, content = _content(raw_text, number)
    match = _COMMAND.match(content)
    return match[1].lower() if match else "<literal>"


def _reason(warning: str) -> str:
    match = re.fullmatch(r"第 [0-9]+ 行：(.*)", warning)
    _require(match is not None, "warning 无法分类")
    return match[1]


def _records(source: dict, result: dict) -> tuple[dict, list, list]:
    kinds, commands, issues_count = Counter(), Counter(), Counter()
    issues, controls = [], []
    reasons = iter(_reason(w) for w in result["warnings"])
    for segment in result["segments"]:
        command = _command(segment["raw_text"], segment["line_start"])
        kinds[segment["kind"]] += 1
        commands[command] += 1
        location = {"path": source["path"], "file_id": source["file_id"],
                    "source_role": source["source_role"], **{
            key: segment[key] for key in ("line_start", "line_end", "byte_start", "byte_end")}}
        if segment["kind"] == "unknown":
            reason = next(reasons)
            category = command + ": " + reason
            issues_count[category] += 1
            issues.append({**location, "command": command, "reason": reason, "category": category,
                           "raw_text": segment["raw_text"], "review_status": "needs_review"})
        if command in {"decision", "predicate"}:
            _, content = _content(segment["raw_text"], segment["line_start"])
            try:
                attributes = compact._TagParser(content).parse().attributes
                parse_error = None
            except compact._TagError as exc:
                attributes, parse_error = {}, str(exc)
            controls.append({**location, "command": command, "kind": segment["kind"],
                             "raw_text": segment["raw_text"], "attributes": attributes,
                             "parse_error": parse_error, "branches_executed": False})
    file_record = {"source": source, "stats": result["stats"], "kind_counts": dict(kinds),
                   "command_counts": dict(commands), "issue_counts": dict(issues_count),
                   "controls": len(controls)}
    return file_record, issues, controls


class _Totals:
    def __init__(self):
        self.files = self.bytes = self.controls = 0
        self.stats, self.kinds, self.commands, self.issues = Counter(), Counter(), Counter(), Counter()
        self.roles, self.role_unknowns = Counter(), Counter()
        self.representatives = {"kind": {}, "command": {}, "issue": {}}

    def add(self, file: dict, result: dict, issues: list):
        self.files += 1
        self.bytes += file["source"]["size"]
        self.controls += file["controls"]
        self.roles[file["source"]["source_role"]] += 1
        self.role_unknowns[file["source"]["source_role"]] += file["stats"]["unknown_lines"]
        self.stats.update(file["stats"])
        self.kinds.update(file["kind_counts"])
        self.commands.update(file["command_counts"])
        self.issues.update(file["issue_counts"])
        for segment in result["segments"]:
            location = {"path": file["source"]["path"], "file_id": file["source"]["file_id"],
                        "source_role": file["source"]["source_role"],
                        "line_start": segment["line_start"], "byte_start": segment["byte_start"]}
            for group, key in (("kind", segment["kind"]),
                               ("command", _command(segment["raw_text"], segment["line_start"]))):
                self._represent(group, key, location)
        for issue in issues:
            self._represent("issue", issue["category"], {key: issue[key] for key in
                            ("path", "file_id", "source_role", "line_start", "byte_start")})

    def _represent(self, group, key, location):
        bucket = self.representatives[group].setdefault(key, [])
        if len(bucket) < REPRESENTATIVE_LIMIT:
            bucket.append(location)

    def summary(self, snapshot: dict, expected: int, selection: str) -> dict:
        return {"schema_version": VERSION, "conversion_version": compact.VERSION, "source": snapshot,
                "code_sha256": _code(), "automatic_only": True, "notice": NOTICE,
                "reading_chars_note": READING_CHARS_NOTE, "source_role_policy": SOURCE_ROLE_POLICY,
                "source_role_counts": dict(self.roles), "source_role_unknown_counts": dict(self.role_unknowns),
                "human_corrections_applied": False, "branches_executed": False,
                "selection": selection, "inventory_story_files": expected,
                "files": self.files, "source_bytes": self.bytes, "stats": dict(self.stats),
                "kind_counts": dict(self.kinds), "command_counts": dict(self.commands),
                "issue_counts": dict(self.issues), "controls": self.controls,
                "representative_limit": REPRESENTATIVE_LIMIT, "representatives": self.representatives}


def _generate(db: str | Path, output: str | Path, paths: Sequence[str] | None, *, exporting: bool) -> dict:
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)  # Never reuse even an empty/failed output.
    totals = _Totals()
    index = []
    with _database(db) as connection:
        snapshot, inventory = _snapshot(connection)
        selected = _selection(connection, snapshot, inventory, paths)
        if exporting:
            (root / "stories").mkdir()
        with (root / "files.jsonl").open("xb") as files, (root / "issues.jsonl").open("xb") as issues_out, \
                (root / "controls.jsonl").open("xb") as controls_out:
            for path in selected:
                source, raw, physical = _source(connection, snapshot, inventory[path])
                result = compact.convert_story(raw, expand_body_commands=source["source_role"] != "auxiliary_report")
                _verify(result, source, raw, physical, addressed=False)
                for segment in result["segments"]:
                    segment["source"] = {"file_id": source["file_id"], **{key: segment[key] for key in
                                         ("line_start", "line_end", "byte_start", "byte_end")}}
                    segment["review_status"] = "needs_review" if segment["kind"] == "unknown" else "unreviewed"
                file, issues, controls = _records(source, result)
                files.write(_bytes(file))
                for issue in issues:
                    issues_out.write(_bytes(issue))
                for control in controls:
                    controls_out.write(_bytes(control))
                totals.add(file, result, issues)
                if exporting:
                    relative = "stories/" + source["file_id"] + ".json"
                    payload = _bytes({"source": source, "automatic_only": True,
                                      "human_corrections_applied": False, "branches_executed": False,
                                      "notice": NOTICE, **result})
                    (root / relative).write_bytes(payload)
                    index.append({"path": path, "file_id": source["file_id"], "output": relative,
                                  "source_role": source["source_role"],
                                  "sha256": _sha(payload), "size": len(payload),
                                  "source_sha256": source["sha256"], "segments": len(result["segments"])})
        summary = totals.summary(snapshot, len(inventory), "full" if paths is None else "subset")
        (root / "summary.json").write_bytes(_bytes(summary))
        if exporting:
            (root / "index.jsonl").write_bytes(b"".join(_bytes(row) for row in index))
            artifacts = []
            for path in sorted(p for p in root.rglob("*") if p.is_file()):
                raw = path.read_bytes()
                artifacts.append({"path": path.relative_to(root).as_posix(), "sha256": _sha(raw), "size": len(raw)})
            manifest = {"schema_version": VERSION, "complete": True, "automatic_only": True,
                        "human_corrections_applied": False, "branches_executed": False, "notice": NOTICE,
                        "conversion_version": compact.VERSION, "source": snapshot,
                        "code_sha256": summary["code_sha256"], "selection": summary["selection"],
                        "selected_paths": selected, "inventory_story_files": len(inventory),
                        "files": len(index), "artifacts": artifacts}
            # Publish the completion marker atomically; failed writes leave only
            # an incomplete pending file, never a parseable success manifest.
            pending = root / ".manifest.pending"
            with pending.open("xb") as stream:
                stream.write(_bytes(manifest))
            pending.rename(root / "manifest.json")
    return summary


def scan(db: str | Path, output: str | Path, *, paths: Sequence[str] | None = None) -> dict:
    """Inspect all inventory stories, or an explicit subset, into a NEW directory."""
    return _generate(db, output, paths, exporting=False)


def export_corpus(db: str | Path, output: str | Path, *, paths: Sequence[str] | None = None) -> dict:
    """Write source-addressed automatic stories; manifest.json is the completion marker."""
    return _generate(db, output, paths, exporting=True)


def _read_jsonl(path: Path) -> list:
    raw = path.read_bytes()
    _require(not raw or raw.endswith(b"\n"), f"JSONL 缺少末尾换行: {path.name}")
    # LF only: arbitrary Unicode line separators inside JSON strings stay data.
    return [_load(line) for line in raw.split(b"\n")[:-1]]


def audit(db: str | Path, output: str | Path) -> dict:
    """Read-only independent byte/line/coverage audit, with explicit syntax-rule reuse.

    Never invokes convert_story. Rehashes the exact manifest file set, validates
    inventory completeness and independently walks raw physical lines. Rebuilds
    report counts and all issue/control/file records from audited evidence.
    """
    root = Path(output)
    _require(root.is_dir() and not root.is_symlink(), "导出目录不存在或为符号链接")
    manifest = _load((root / "manifest.json").read_bytes())
    _require(isinstance(manifest, dict) and manifest.get("schema_version") == VERSION
             and manifest.get("complete") is True, "缺少成功 manifest 或版本错误")
    for key, expected in (("automatic_only", True), ("human_corrections_applied", False),
                          ("branches_executed", False), ("notice", NOTICE),
                          ("conversion_version", compact.VERSION), ("code_sha256", _code())):
        _require(manifest.get(key) == expected, f"manifest {key} 不符")
    artifacts = manifest.get("artifacts")
    _require(isinstance(artifacts, list), "manifest artifacts 无效")
    declared = {}
    for entry in artifacts:
        _require(isinstance(entry, dict), "manifest artifact 无效")
        relative = _relative_path(entry.get("path"))
        _require(relative not in declared and relative != "manifest.json", "manifest artifact 重复或自引用")
        declared[relative] = entry
    actual = set()
    for path in root.rglob("*"):
        _require(not path.is_symlink(), f"导出中不允许符号链接: {path}")
        _require(path.is_file() or path.is_dir(), f"导出中存在非常规文件: {path}")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
    _require(actual == set(declared) | {"manifest.json"}, "导出文件集合与 manifest 不符（遗漏/额外文件）")
    for relative, entry in declared.items():
        raw = (root / relative).read_bytes()
        _require(type(entry.get("size")) is int and entry["size"] == len(raw)
                 and entry.get("sha256") == _sha(raw), f"导出文件哈希/size 不符: {relative}")
    index = _read_jsonl(root / "index.jsonl")
    files = _read_jsonl(root / "files.jsonl")
    all_issues = _read_jsonl(root / "issues.jsonl")
    all_controls = _read_jsonl(root / "controls.jsonl")
    totals = _Totals()
    issues_cursor = controls_cursor = 0
    with _database(db) as connection:
        snapshot, inventory = _snapshot(connection)
        _require(manifest.get("source") == snapshot, "manifest 来源快照不符")
        mode = manifest.get("selection")
        paths = manifest.get("selected_paths")
        _require(mode in {"full", "subset"} and isinstance(paths, list)
                 and all(isinstance(path, str) for path in paths), "manifest selection 无效")
        selected = _selection(connection, snapshot, inventory, None if mode == "full" else paths)
        _require(paths == selected, "manifest 选择集合遗漏/重复/顺序错误")
        _require(type(manifest.get("files")) is int and manifest["files"] == len(selected)
                 and manifest.get("inventory_story_files") == len(inventory), "manifest 文件数量不符")
        _require(len(index) == len(files) == len(selected), "index/files 文件遗漏或重复")
        expected_artifacts = {"summary.json", "files.jsonl", "issues.jsonl", "controls.jsonl", "index.jsonl"}
        for path, indexed, recorded in zip(selected, index, files):
            source, raw, physical = _source(connection, snapshot, inventory[path])
            relative = "stories/" + source["file_id"] + ".json"
            expected_artifacts.add(relative)
            payload = (root / relative).read_bytes()
            result = _load(payload)
            _require(isinstance(result, dict) and result.get("source") == source,
                     f"导出 source 不符: {path}")
            _require(result.get("automatic_only") is True
                     and result.get("human_corrections_applied") is False
                     and result.get("branches_executed") is False and result.get("notice") == NOTICE,
                     f"导出自动/审核声明错误: {path}")
            _verify(result, source, raw, physical, addressed=True)
            expected_index = {"path": path, "file_id": source["file_id"], "output": relative,
                              "source_role": source["source_role"],
                              "sha256": _sha(payload), "size": len(payload),
                              "source_sha256": source["sha256"], "segments": len(physical)}
            _require(indexed == expected_index, f"index 路径/哈希/位置/重复错误: {path}")
            file, issues, controls = _records(source, result)
            _require(recorded == file, f"files 统计错误: {path}")
            _require(all_issues[issues_cursor:issues_cursor + len(issues)] == issues,
                     f"issues 遗漏/定位/原文/分类错误: {path}")
            _require(all_controls[controls_cursor:controls_cursor + len(controls)] == controls,
                     f"controls 遗漏/顺序/属性错误: {path}")
            issues_cursor += len(issues)
            controls_cursor += len(controls)
            totals.add(file, result, issues)
        _require(set(declared) == expected_artifacts, "manifest 包含非约定产物或遗漏产物")
        _require(len(all_issues) == issues_cursor and len(all_controls) == controls_cursor,
                 "issues/controls 包含重复或额外记录")
        summary = totals.summary(snapshot, len(inventory), mode)
        _require(_load((root / "summary.json").read_bytes()) == summary, "summary 统计/代表位置错误")
    return {"status": "ok", "files": totals.files, "source_bytes": totals.bytes,
            "segments": totals.stats["source_lines"], "unknown_lines": totals.stats["unknown_lines"],
            "controls": totals.controls, "selection": mode, "commit": COMMIT,
            "automatic_only": True, "branches_executed": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="固定剧情语料的只读体检、自动导出与证据验收")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scan", "export", "audit"):
        sub = commands.add_parser(name)
        sub.add_argument("--db", required=True, type=Path)
        sub.add_argument("--output", required=True, type=Path)
        if name != "audit":
            sub.add_argument("--path", action="append", help="inventory 内剧情路径，可重复；省略表示全量")
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            result = audit(args.db, args.output)
        else:
            operation = scan if args.command == "scan" else export_corpus
            result = operation(args.db, args.output, paths=args.path)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (RawValidationError, OSError, UnicodeError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
