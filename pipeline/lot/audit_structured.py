"""Read-only audit of the three complete, parser-versioned JSON indexes.

Pointers, types and values come from an independent ``json.loads`` tree walk.
Exact byte boundaries are additionally compared with ``parse_fields``; that
boundary check reuses the importer parser and is not independent validation.
This module makes no judgment about identities, unlock conditions or meaning.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import sys
from time import monotonic
from typing import Any, Iterator

from .json_fields import JsonFieldError, parse_fields
from .raw import (RawValidationError, _check_database, _identity, _json,
                  _metadata, _read_verified)
from .structured import PARSER_VERSION, TABLES


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise RawValidationError("JSON 数字不是有限值")
        return "number"
    raise RawValidationError(f"不支持的 JSON 值类型: {type(value).__name__}")


def _walk(value: Any, pointer: str = "") -> Iterator[tuple[str, str, Any]]:
    """Enumerate every value and canonical RFC 6901 address, including roots."""
    yield pointer, _kind(value), value
    if isinstance(value, dict):
        for key, child in value.items():
            token = key.replace("~", "~0").replace("/", "~1")
            yield from _walk(child, pointer + "/" + token)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, pointer + "/" + str(index))


def _provenance(connection: sqlite3.Connection, record: dict, digest: str) -> str:
    repo = record["repo"].removesuffix("/").removesuffix(".git")
    snapshot_id = _identity("snapshot", repo, record["commit"])
    row = connection.execute(
        "SELECT snapshot_id, inventory_sha256, data_version, commit_date, metadata_json "
        "FROM snapshot WHERE repo = ? AND source_commit = ?", (repo, record["commit"]),
    ).fetchone()
    if row is None or row[:4] != (snapshot_id, digest, record["data_version"], record["commit_date"]):
        raise RawValidationError("快照 provenance 与 metadata 不一致或快照不存在")
    try:
        saved = json.loads(row[4])
        # Reverification time and inventory order are not immutable provenance.
        same = (saved["repo"].removesuffix("/").removesuffix(".git") == repo
                and all(saved[key] == record[key] for key in (
                    "schema_version", "commit", "data_version", "commit_date", "data_version_file"))
                and sorted(saved["inventory"], key=lambda entry: entry["path"])
                == sorted(record["inventory"], key=lambda entry: entry["path"]))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RawValidationError("快照保存的 metadata_json 无效") from exc
    if not same:
        raise RawValidationError("快照保存的 metadata_json provenance 与 metadata 不一致")
    return snapshot_id


def _audit_file(connection: sqlite3.Connection, root: Path, snapshot_id: str,
                entry: dict) -> dict:
    path = entry["path"]
    rows = connection.execute(
        "SELECT file_id, sha256, size, raw_bytes, line_count FROM source_file "
        "WHERE snapshot_id = ? AND path = ?", (snapshot_id, path),
    ).fetchall()
    if len(rows) != 1:
        raise RawValidationError(f"结构化快照不完整：缺少唯一文件 {path}；需要完整三表")
    file_id, sha256, size, raw, line_count = rows[0]
    if (file_id != _identity("file", snapshot_id, path, entry["sha256"])
            or (sha256, size) != (entry["sha256"], entry["size"])
            or not isinstance(raw, bytes) or len(raw) != size
            or hashlib.sha256(raw).hexdigest() != sha256):
        raise RawValidationError(f"库内原始文件 ID、SHA256 或大小与 metadata 不一致: {path}")
    try:
        source_raw = _read_verified(root, entry)
    except (OSError, UnicodeError, RawValidationError) as exc:
        raise RawValidationError(f"源文件校验失败: {path}: {exc}") from exc
    if raw != source_raw:
        raise RawValidationError(f"源文件与库内原始字节不一致: {path}")

    expected_lines = []
    offset = 0
    for number, line in enumerate(raw.splitlines(keepends=True), 1):
        expected_lines.append((number, offset, offset + len(line)))
        offset += len(line)
    actual_lines = connection.execute(
        "SELECT line_number, byte_start, byte_end FROM source_line "
        "WHERE file_id = ? ORDER BY line_number", (file_id,),
    ).fetchall()
    if line_count != len(expected_lines) or offset != size or actual_lines != expected_lines:
        raise RawValidationError(f"物理行数量或字节区间不一致: {path}")

    try:
        expected = {pointer: (kind, value) for pointer, kind, value in _walk(json.loads(raw))}
        # Only this exact-span comparison reuses the importing parser.
        spans = {node.pointer: (node.json_type, node.byte_start, node.byte_end)
                 for node in parse_fields(raw)}
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RawValidationError(f"JSON 独立解码或字节区间解析失败: {path}: {exc}") from exc
    if spans.keys() != expected.keys():
        raise RawValidationError(f"解析器与独立 JSON 遍历的地址覆盖不一致: {path}")
    document = connection.execute(
        "SELECT node_count FROM json_document WHERE file_id = ? AND parser_version = ?",
        (file_id, PARSER_VERSION),
    ).fetchone()
    if document is None:
        raise RawValidationError(f"缺少当前解析版本 {PARSER_VERSION} 的 json_document: {path}")
    if document[0] != len(expected):
        raise RawValidationError(f"json_document 节点总数与独立遍历不一致: {path}")
    fields = connection.execute(
        "SELECT field_id, pointer, json_type, byte_start, byte_end FROM json_field "
        "WHERE file_id = ? AND parser_version = ?", (file_id, PARSER_VERSION),
    ).fetchall()
    actual_pointers = {row[1] for row in fields}
    if len(fields) != len(expected) or actual_pointers != expected.keys():
        raise RawValidationError(
            f"字段索引不完整或地址覆盖不一致: {path}；实际 {len(fields)} / 应有 {len(expected)} 节点；"
            "样本索引须先完成全量导入")
    for field_id, pointer, kind, begin, end in fields:
        expected_kind, expected_value = expected[pointer]
        if field_id != _identity("field", file_id, PARSER_VERSION, pointer):
            raise RawValidationError(f"字段稳定 ID 不一致: {path} {pointer!r}")
        if kind != expected_kind:
            raise RawValidationError(f"字段类型与独立遍历不一致: {path} {pointer!r}")
        if (type(begin) is not int or type(end) is not int or not 0 <= begin < end <= size):
            raise RawValidationError(f"字段字节区间越界: {path} {pointer!r}")
        try:
            literal_value = json.loads(raw[begin:end])
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise RawValidationError(f"字段原始字面值不是合法 JSON: {path} {pointer!r}") from exc
        if _kind(literal_value) != expected_kind or literal_value != expected_value:
            raise RawValidationError(f"字段原始字面值与独立遍历值不一致: {path} {pointer!r}")
        if (kind, begin, end) != spans[pointer]:
            raise RawValidationError(f"字段字节区间与解析器复核不一致: {path} {pointer!r}")
    return {"path": path, "file_id": file_id, "nodes": len(expected),
            "bytes": size, "physical_lines": line_count}


def audit(source: str | Path, metadata: str | Path, db: str | Path) -> dict:
    """Require complete current-version indexes for TABLES in this snapshot.

    Other files, snapshots and parser versions may coexist. Open an existing DB
    with mode=ro; no import, schema creation or database update is performed.
    """
    started = monotonic()
    record, inventory, digest = _metadata(metadata)
    missing = [path for path in TABLES if path not in inventory]
    if missing:
        raise RawValidationError("metadata 缺少结构化来源三表: " + ", ".join(missing))
    root = Path(source).absolute()
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise RawValidationError("源目录路径不允许符号链接")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise RawValidationError(f"源目录不是目录: {root}")
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")  # One consistent read view, including concurrent imports.
        _check_database(connection)
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RawValidationError("SQLite integrity_check 完整性检查失败")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise RawValidationError("SQLite foreign_key_check 外键检查失败")
        snapshot_id = _provenance(connection, record, digest)
        tables = [_audit_file(connection, root, snapshot_id, inventory[path]) for path in TABLES]
    return {"commit": record["commit"], "snapshot_id": snapshot_id,
            "parser_version": PARSER_VERSION, "files": len(tables),
            "bytes": sum(table["bytes"] for table in tables),
            "physical_lines": sum(table["physical_lines"] for table in tables),
            "total_nodes": sum(table["nodes"] for table in tables), "tables": tables,
            "integrity_check": "ok", "foreign_key_check": "ok",
            "pointer_type_value_check": "independent json.loads traversal",
            "byte_span_check": "parse_fields (reuses importer parser)",
            "elapsed_seconds": round(monotonic() - started, 3)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读验收完整三表 JSON 字段、原始字节及物理行")
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        print(_json(audit(args.source, args.metadata, args.db)))
        return 0
    except (RawValidationError, JsonFieldError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f"结构化原文验收失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
