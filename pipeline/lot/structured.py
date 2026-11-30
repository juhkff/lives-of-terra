"""Append-only JSON field indexes over the shared raw-file store.

Pointers address values inside an immutable file version. Parser-versioned index
records may be populated by sample pointers first, then completed idempotently.
Metadata from lot.source is the provenance authority; no source is modified.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Sequence

from .json_fields import JsonFieldError, parse_fields
from .raw import (IngestError, RawValidationError, _check_database, _existing_snapshot,
                  _identity, _json, _line_spans, _metadata, _open_database,
                  _read_verified, _relative_path, query_lines)


PARSER_VERSION = "json-pointer-v1"
TABLES = tuple("zh_CN/gamedata/excel/" + name for name in (
    "handbook_info_table.json", "charword_table.json", "handbook_table.json",
))
_SCHEMA = """
CREATE TABLE IF NOT EXISTS json_document (
    file_id TEXT NOT NULL REFERENCES source_file(file_id),
    parser_version TEXT NOT NULL,
    node_count INTEGER NOT NULL CHECK (node_count >= 1),
    PRIMARY KEY (file_id, parser_version)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS json_field (
    field_id TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    pointer TEXT NOT NULL,
    json_type TEXT NOT NULL CHECK (json_type IN ('object','array','string','number','boolean','null')),
    byte_start INTEGER NOT NULL CHECK (byte_start >= 0),
    byte_end INTEGER NOT NULL CHECK (byte_end > byte_start),
    UNIQUE (file_id, parser_version, pointer),
    FOREIGN KEY (file_id, parser_version) REFERENCES json_document(file_id, parser_version)
) ;
"""


def _extension(connection: sqlite3.Connection) -> None:
    protection = []
    keys = {"json_document": "file_id = NEW.file_id AND parser_version = NEW.parser_version",
            "json_field": "field_id = NEW.field_id OR (file_id = NEW.file_id AND parser_version = NEW.parser_version AND pointer = NEW.pointer)"}
    for table, duplicate in keys.items():
        for operation in ("UPDATE", "DELETE"):
            protection.append(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()} BEFORE {operation} ON {table} "
                              "BEGIN SELECT RAISE(ABORT, 'raw records are append-only'); END;")
        protection.append(f"CREATE TRIGGER IF NOT EXISTS {table}_no_replace BEFORE INSERT ON {table} "
                          f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {duplicate}) "
                          "BEGIN SELECT RAISE(ABORT, 'raw records are append-only'); END;")
    connection.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\n" + "\n".join(protection) + "\nCOMMIT;")


def ingest(source: str | Path, metadata: str | Path, db: str | Path, *,
           paths: Sequence[str] | None = None, all_files: bool = False,
           pointers: Sequence[str] | None = None) -> dict[str, Any]:
    """Index explicit source files, optionally only exact sample pointers.

    Each file's raw bytes, physical lines and selected fields commit together.
    A partial index is not a complete document: total/indexed counts report this.
    Repeated files and pointers are verified before reuse, never overwritten.
    """
    if bool(paths) == bool(all_files):
        raise RawValidationError("必须显式选择 paths 或 all_files，且不能同时选择")
    if pointers is not None and not pointers:
        raise RawValidationError("样本 pointers 不能为空数组；省略才表示全节点")
    record, inventory, digest = _metadata(metadata)
    selected = list(TABLES) if all_files else list(dict.fromkeys(paths or ()))
    for path in selected:
        _relative_path(path)
        if path not in TABLES or path not in inventory:
            raise RawValidationError(f"仅允许 inventory 内的三种档案/语音表: {path}")
    root = Path(source).absolute()
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise RawValidationError("源目录路径不允许符号链接")
    root = root.resolve(strict=True)
    target = Path(db).resolve()
    if target.is_relative_to(root) or target == Path(metadata).resolve():
        raise RawValidationError("数据库必须位于源目录之外，且不能覆盖 metadata")
    repo = record["repo"].removesuffix("/").removesuffix(".git")
    snapshot_id = _identity("snapshot", repo, record["commit"])
    completed = []
    with closing(_open_database(target)) as connection:
        _existing_snapshot(connection, snapshot_id, digest, record)
        _extension(connection)
        for path in selected:
            try:
                entry = inventory[path]
                raw = _read_verified(root, entry)
                nodes = parse_fields(raw)
                by_pointer = {node.pointer: node for node in nodes}
                chosen = list(by_pointer) if pointers is None else list(dict.fromkeys(pointers))
                for pointer in chosen:
                    if not isinstance(pointer, str) or pointer not in by_pointer:
                        raise RawValidationError(f"JSON Pointer 不存在或不规范: {pointer!r}")
                file_id = _identity("file", snapshot_id, path, entry["sha256"])
                spans = _line_spans(raw)
                added = 0
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if not _existing_snapshot(connection, snapshot_id, digest, record):
                        connection.execute("INSERT INTO snapshot VALUES (?, ?, ?, ?, ?, ?, ?)", (
                            snapshot_id, repo, record["commit"], record["commit_date"], record["data_version"], digest, _json(record)))
                    existing = connection.execute("SELECT 1 FROM source_file WHERE file_id = ?", (file_id,)).fetchone() is not None
                    if not existing:
                        connection.execute("INSERT INTO source_file VALUES (?, ?, ?, ?, ?, ?, ?)", (
                            file_id, snapshot_id, path, entry["sha256"], len(raw), raw, len(spans)))
                        connection.executemany("INSERT INTO source_line VALUES (?, ?, ?, ?)", (
                            (file_id, number, start, end) for number, start, end in spans))
                    document = connection.execute("SELECT node_count FROM json_document WHERE file_id = ? AND parser_version = ?",
                                                  (file_id, PARSER_VERSION)).fetchone()
                    if document is None:
                        connection.execute("INSERT INTO json_document VALUES (?, ?, ?)", (file_id, PARSER_VERSION, len(nodes)))
                    elif document[0] != len(nodes):
                        raise RawValidationError("解析版本冲突：同一文件的节点数量改变")
                    values = []
                    previous = {row[0]: row[1:] for row in connection.execute(
                        "SELECT pointer, json_type, byte_start, byte_end FROM json_field WHERE file_id = ? AND parser_version = ?",
                        (file_id, PARSER_VERSION))}
                    for pointer in chosen:
                        node = by_pointer[pointer]
                        position = (node.json_type, node.byte_start, node.byte_end)
                        if pointer in previous:
                            if previous[pointer] != position:
                                raise RawValidationError(f"解析版本冲突：{pointer}")
                        else:
                            values.append((_identity("field", file_id, PARSER_VERSION, pointer), file_id,
                                           PARSER_VERSION, pointer, *position))
                    connection.executemany("INSERT INTO json_field VALUES (?, ?, ?, ?, ?, ?, ?)", values)
                    added = len(values)
                indexed = len(previous) + added
                completed.append({"file_id": file_id, "path": path, "status": "existing" if existing else "inserted",
                                  "added_fields": added, "indexed_nodes": indexed, "total_nodes": len(nodes),
                                  "complete": indexed == len(nodes)})
            except (RawValidationError, JsonFieldError, OSError, UnicodeError, sqlite3.Error) as exc:
                raise IngestError(path, completed, exc) from exc
    return {"snapshot_id": snapshot_id, "parser_version": PARSER_VERSION, "files": completed,
            "added_fields": sum(file["added_fields"] for file in completed)}


def query(db: str | Path, file_id: str, pointer: str, *,
          parser_version: str = PARSER_VERSION, context_lines: int = 1) -> dict[str, Any]:
    """Read an indexed address from stored bytes, without opening the checkout."""
    if type(context_lines) is not int or context_lines < 0:
        raise RawValidationError("context_lines 必须为非负整数")
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _check_database(connection)
        row = connection.execute("""
            SELECT j.field_id, j.json_type, j.byte_start, j.byte_end,
                   substr(f.raw_bytes, j.byte_start + 1, j.byte_end - j.byte_start),
                   f.path, f.sha256, f.snapshot_id, f.line_count, s.repo, s.source_commit, s.data_version
            FROM json_field j JOIN source_file f USING (file_id) JOIN snapshot s USING (snapshot_id)
            WHERE j.file_id = ? AND j.parser_version = ? AND j.pointer = ?
        """, (file_id, parser_version, pointer)).fetchone()
        if row is None:
            raise RawValidationError("文件/JSON Pointer/解析版本不存在或尚未索引")
        field_id, kind, begin, end, literal, path, sha256, snapshot_id, line_count, repo, commit, version = row
        first, last = connection.execute("""
            SELECT MIN(line_number), MAX(line_number) FROM source_line
            WHERE file_id = ? AND byte_end > ? AND byte_start < ?
        """, (file_id, begin, end)).fetchone()
    context = query_lines(db, file_id, max(1, first - context_lines), min(line_count, last + context_lines))
    raw_text = literal.decode("utf-8")
    return {"field_id": field_id, "file_id": file_id, "pointer": pointer, "parser_version": parser_version,
            "json_type": kind, "byte_start": begin, "byte_end": end, "raw_text": raw_text,
            "value": json.loads(raw_text), "path": path, "sha256": sha256, "snapshot_id": snapshot_id,
            "repo": repo, "commit": commit, "data_version": version,
            "parent_pointer": pointer.rsplit("/", 1)[0] if pointer else None,
            "line_start": first, "line_end": last,
            "context": {"start": context["start"], "end": context["end"], "text": context["text"]}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="档案与语音 JSON 的追加式字段地址、原始字节回查")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("ingest")
    load.add_argument("--source", required=True, type=Path)
    load.add_argument("--metadata", required=True, type=Path)
    load.add_argument("--db", required=True, type=Path)
    selection = load.add_mutually_exclusive_group(required=True)
    selection.add_argument("--path", action="append")
    selection.add_argument("--all", action="store_true")
    load.add_argument("--pointer", action="append", help="只索引这些精确地址作为样本；省略则索引全节点")
    get = commands.add_parser("field")
    get.add_argument("--db", required=True, type=Path)
    get.add_argument("--file-id", required=True)
    get.add_argument("--pointer", required=True)
    get.add_argument("--parser-version", default=PARSER_VERSION)
    get.add_argument("--context-lines", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        if args.command == "ingest":
            result = ingest(args.source, args.metadata, args.db, paths=args.path, all_files=args.all, pointers=args.pointer)
        else:
            result = query(args.db, args.file_id, args.pointer, parser_version=args.parser_version, context_lines=args.context_lines)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (RawValidationError, JsonFieldError, OSError, UnicodeError, sqlite3.Error) as exc:
        error = {"error": str(exc)}
        if isinstance(exc, IngestError):
            error.update({"failed_path": exc.failed_path, "completed_files": exc.completed,
                          "atomicity": "per-file; earlier files remain committed"})
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
