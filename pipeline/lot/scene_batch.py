"""Validate and import sparse responses from batched scene-reading agents."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys

from . import raw, scene_memory


def _require(condition, message):
    if not condition:
        raise scene_memory.SceneMemoryError(message)


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=raw._unique_object)


def expand(request: dict, response: dict, catalog: dict[str, str], *, run: str) -> dict:
    """Expand a compact agent reply into the ordinary scene-memory protocol."""
    _require(isinstance(response, dict) and set(response) == {"speaker_labels", "mentions"},
             "回复须含 speaker_labels 与 mentions")
    speaker_labels, items = response["speaker_labels"], response["mentions"]
    _require(isinstance(speaker_labels, dict) and isinstance(items, list), "回复字段类型不符")
    inputs = request["inputs"]
    target = inputs[0]
    expected = {row["line"]: row["raw_name"] for row in target["rows"]
                if target["start"] <= row["line"] <= target["end"] and row["raw_name"] is not None}
    for raw_name, label in speaker_labels.items():
        _require(raw_name == label or (raw_name == "W" and label == "维什戴尔"),
                 f"非字面署名须逐行给出依据: {raw_name}")
        _require(raw_name in expected.values() and isinstance(label, str) and label in catalog,
                 f"署名或人物不在输入目录中: {raw_name}")

    mentions = []
    speakers = set()
    for item in items:
        _require(isinstance(item, list) and len(item) == 4, "人物出现须包含行、角色、人物和引用")
        line, role, label, references = item
        _require(type(line) is int and isinstance(role, str), "人物出现行或角色无效")
        _require(label is None or isinstance(label, str) and label in catalog, "人物不在输入目录中")
        _require(isinstance(references, list), "引用须为数组")
        evidence = []
        for ref in references:
            _require(isinstance(ref, list) and len(ref) == 2, "引用须包含输入编号和行号")
            index, number = ref
            _require(type(index) is int and 0 <= index < len(inputs) and type(number) is int,
                     "引用输入编号或行号无效")
            evidence.append({"job_id": inputs[index]["job_id"], "line": number})
        mentions.append({"line": line, "role": role, "person_id": catalog.get(label), "evidence": evidence})
        if role == "speaker":
            speakers.add(line)

    for line, raw_name in expected.items():
        if line not in speakers:
            mentions.append({"line": line, "role": "speaker", "person_id": catalog.get(speaker_labels.get(raw_name)),
                             "evidence": [{"job_id": target["job_id"], "line": line}]})
    return {"run": run, "mentions": sorted(mentions, key=lambda item: (item["line"], item["role"]))}


def import_batch(raw_db, memory_db, directory: Path, catalog: dict[str, str], response_paths, *, run: str):
    """Append each result independently. Reusing the same files is idempotent."""
    results = {}
    for path in response_paths:
        batch = load_json(path)
        _require(isinstance(batch, dict) and bool(batch), "批次须为非空任务对象")
        for case, response in batch.items():
            _require(re.fullmatch(r"J[0-9]+", case) is not None and case not in results,
                     f"任务编号重复或无效: {case}")
            try:
                request = load_json(directory / f"{case}.request.json")
                result = expand(request, response, catalog, run=run)
                results[case] = scene_memory.record(raw_db, memory_db, request, result)["result_id"]
            except (ValueError, KeyError, TypeError) as exc:
                raise scene_memory.SceneMemoryError(f"{case}: {exc}") from exc
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-db", default="data/records/raw.sqlite3")
    parser.add_argument("--memory-db", required=True)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("response", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        results = import_batch(args.raw_db, args.memory_db, args.requests, load_json(args.catalog),
                               args.response, run=args.run)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(results, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
