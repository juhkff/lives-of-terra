"""Append-only raw story records, using verified ``lot.source`` v1 metadata.

Each file is one transaction, including its snapshot, bytes, lines and names.
Earlier files remain committed if a later file fails; retrying is idempotent.
Metadata is the provenance authority (not an independent Git verification).
Stop writers to the source while importing. No source files are modified.

Physical lines end in LF, CRLF or CR, including those bytes in the line span.
A terminal newline does not create an extra line; an empty file has zero lines.
Name commands allow indentation, assignment whitespace, either quote style and
additional attributes. Commands are case-insensitive; name values stay exact.
Only complete tags without escapes are indexed. Unsupported syntax remains raw.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import sys
from typing import Any, Sequence


SCHEMA_VERSION = 1
APPLICATION_ID = 0x4C4F5452  # LOTR: distinguish this DB from other SQLite files.
STORY_PREFIX = "zh_CN/gamedata/story/"
_QUOTED = rb'''(?:"[^"\\\r\n]*"|'[^'\\\r\n]*')'''
_NAME = re.compile(rb"^[ \t]*\[name[ \t]*=[ \t]*(?P<name>" + _QUOTED + rb")", re.IGNORECASE)
_ATTRIBUTE = re.compile(
    rb"[ \t]*,[ \t]*(?P<key>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(?:"
    + _QUOTED + rb"|[A-Za-z0-9_.$#:+/\-]+)",
)
_TAG_END = re.compile(rb"[ \t]*\]")
_NEWLINE = re.compile(rb"\r\n|\r|\n")


class RawValidationError(ValueError):
    """Invalid metadata, source bytes, selection or database."""


class IngestError(RawValidationError):
    """One file failed; ``completed`` lists already committed file results."""

    def __init__(self, path: str, completed: list[dict[str, Any]], cause: Exception):
        self.failed_path = path
        self.completed = completed.copy()
        super().__init__(f"{path}: {cause}；此前 {len(completed)} 份文件已完成并保留（逐文件事务）")


_SCHEMA = """
CREATE TABLE snapshot (
    snapshot_id TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    source_commit TEXT NOT NULL,
    commit_date TEXT NOT NULL,
    data_version TEXT NOT NULL,
    inventory_sha256 TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    UNIQUE (repo, source_commit)
);
CREATE TABLE source_file (
    file_id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshot(snapshot_id),
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size >= 0),
    raw_bytes BLOB NOT NULL CHECK (typeof(raw_bytes) = 'blob' AND length(raw_bytes) = size),
    line_count INTEGER NOT NULL CHECK (line_count >= 0),
    UNIQUE (snapshot_id, path)
);
CREATE TABLE source_line (
    file_id TEXT NOT NULL REFERENCES source_file(file_id),
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    byte_start INTEGER NOT NULL CHECK (byte_start >= 0),
    byte_end INTEGER NOT NULL CHECK (byte_end > byte_start),
    PRIMARY KEY (file_id, line_number)
) WITHOUT ROWID;
CREATE TABLE display_name_occurrence (
    file_id TEXT NOT NULL,
    line_number INTEGER NOT NULL,
    raw_name TEXT NOT NULL,
    PRIMARY KEY (file_id, line_number),
    FOREIGN KEY (file_id, line_number) REFERENCES source_line(file_id, line_number)
) WITHOUT ROWID;
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _identity(kind: str, *parts: str) -> str:
    return kind + "_" + hashlib.sha256(_json(parts).encode("utf-8")).hexdigest()


def _relative_path(value: Any) -> str:
    if (not isinstance(value, str) or not value or "\\" in value or "\0" in value
            or PurePosixPath(value).is_absolute()
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise RawValidationError(f"路径必须为规范的相对 POSIX 路径: {value!r}")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise RawValidationError(f"路径必须为有效 UTF-8: {value!r}") from exc
    return value


def _nonempty_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RawValidationError(f"metadata {label} 必须为非空字符串")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise RawValidationError(f"metadata {label} 必须为有效 UTF-8") from exc
    return value


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise RawValidationError(f"metadata JSON 重复字段: {key}")
        result[key] = value
    return result


def _metadata(path: str | Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str]:
    try:
        with Path(path).open(encoding="utf-8") as stream:
            metadata = json.load(stream, object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RawValidationError(f"无法读取 metadata: {exc}") from exc
    return _metadata_document(metadata)


def _metadata_document(metadata: Any) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str]:
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != 1):
        raise RawValidationError("metadata schema_version 必须为 1")
    for field in ("repo", "commit", "data_version", "commit_date", "fetched_at"):
        _nonempty_text(metadata.get(field), field)
    if metadata["repo"] != metadata["repo"].strip():
        raise RawValidationError("metadata repo 不允许首尾空白")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", metadata["commit"]):
        raise RawValidationError("metadata commit 必须为完整的小写 Git 对象哈希")
    for field in ("commit_date", "fetched_at"):
        try:
            parsed = datetime.fromisoformat(metadata[field])
            if parsed.utcoffset() is None:
                raise ValueError("missing timezone")
        except ValueError as exc:
            raise RawValidationError(f"metadata {field} 必须为带时区的 ISO 日期") from exc
    version_file = metadata.get("data_version_file")
    if not isinstance(version_file, dict):
        raise RawValidationError("metadata 缺少 data_version_file")
    _relative_path(version_file.get("path"))
    content = _nonempty_text(version_file.get("content"), "data_version_file.content")
    if content.splitlines()[0].strip() != metadata["data_version"]:
        raise RawValidationError("metadata data_version 与 data_version_file 不符")
    entries = metadata.get("inventory")
    if not isinstance(entries, list):
        raise RawValidationError("metadata inventory 必须为数组")
    if type(metadata.get("files")) is not int or metadata["files"] != len(entries):
        raise RawValidationError("metadata files 与 inventory 数目不符")
    inventory = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise RawValidationError("metadata inventory 条目必须为对象")
        relative = _relative_path(entry.get("path"))
        if relative in inventory:
            raise RawValidationError(f"metadata inventory 路径重复: {relative}")
        if type(entry.get("size")) is not int or entry["size"] < 0:
            raise RawValidationError(f"metadata 文件大小无效: {relative}")
        if not isinstance(entry.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise RawValidationError(f"metadata SHA256 无效: {relative}")
        inventory[relative] = {key: entry[key] for key in ("path", "size", "sha256")}
    version_bytes = content.encode("utf-8")
    version_entry = inventory.get(version_file["path"])
    if (version_entry is None or version_entry["size"] != len(version_bytes)
            or version_entry["sha256"] != hashlib.sha256(version_bytes).hexdigest()):
        raise RawValidationError("metadata data_version_file 与 inventory 不符")
    # Ordering and a later verification time do not change immutable identity.
    digest = hashlib.sha256(_json(sorted(inventory.values(), key=lambda e: e["path"])).encode("utf-8")).hexdigest()
    return metadata, inventory, digest


def _read_verified(source: Path, entry: dict[str, Any]) -> bytes:
    """Open each component without following symlinks, then verify actual bytes."""
    directory = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = entry["path"].split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as stream:
            actual = os.fstat(stream.fileno())
            if not stat.S_ISREG(actual.st_mode):
                raise RawValidationError("源文件必须为普通文件，不允许符号链接")
            if actual.st_size != entry["size"]:
                raise RawValidationError("文件大小与 metadata 不符")
            raw = stream.read(entry["size"] + 1)
    finally:
        os.close(directory)
    if len(raw) != entry["size"]:
        raise RawValidationError("文件大小与 metadata 不符")
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise RawValidationError("文件 SHA256 与 metadata 不符")
    raw.decode("utf-8", errors="strict")
    return raw


def _line_spans(raw: bytes) -> list[tuple[int, int, int]]:
    spans = []
    start = 0
    for newline in _NEWLINE.finditer(raw):
        end = newline.end()
        spans.append((len(spans) + 1, start, end))
        start = end
    if start < len(raw):
        spans.append((len(spans) + 1, start, len(raw)))
    return spans


def _display_name(line: bytes) -> str | None:
    match = _NAME.match(line)
    if match is None:
        return None
    value = match["name"][1:-1]  # Keep the literal value, including all whitespace.
    cursor = match.end()
    while _TAG_END.match(line, cursor) is None:
        attribute = _ATTRIBUTE.match(line, cursor)
        if attribute is None or attribute["key"].lower() == b"name":
            return None
        cursor = attribute.end()
    return value.decode("utf-8")


def _check_database(connection: sqlite3.Connection) -> None:
    if (connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise RawValidationError("数据库 application_id/schema version 不支持")


def _open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA recursive_triggers = ON")
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if (not tables and connection.execute("PRAGMA user_version").fetchone()[0] == 0
                and connection.execute("PRAGMA application_id").fetchone()[0] == 0):
            protection = []
            keys = {
                "snapshot": "snapshot_id = NEW.snapshot_id OR (repo = NEW.repo AND source_commit = NEW.source_commit)",
                "source_file": "file_id = NEW.file_id OR (snapshot_id = NEW.snapshot_id AND path = NEW.path)",
                "source_line": "file_id = NEW.file_id AND line_number = NEW.line_number",
                "display_name_occurrence": "file_id = NEW.file_id AND line_number = NEW.line_number",
            }
            for table, duplicate in keys.items():
                for operation in ("UPDATE", "DELETE"):
                    protection.append(f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table} "
                                      "BEGIN SELECT RAISE(ABORT, 'raw records are append-only'); END;")
                # REPLACE otherwise bypasses delete triggers on connections with
                # recursive_triggers=OFF (SQLite's default).
                protection.append(f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} "
                                  f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {duplicate}) "
                                  "BEGIN SELECT RAISE(ABORT, 'raw records are append-only'); END;")
            connection.executescript("BEGIN;\n" + _SCHEMA + "\n" + "\n".join(protection)
                                     + f"\nPRAGMA application_id = {APPLICATION_ID};"
                                     + f"\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;")
        _check_database(connection)
        return connection
    except Exception:
        connection.close()
        raise


def _existing_snapshot(
    connection: sqlite3.Connection, snapshot_id: str, digest: str, record: dict[str, Any],
) -> bool:
    old = connection.execute(
        "SELECT inventory_sha256, data_version, commit_date FROM snapshot WHERE snapshot_id = ?",
        (snapshot_id,),
    ).fetchone()
    if old is not None and old != (digest, record["data_version"], record["commit_date"]):
        raise RawValidationError("同 repo/commit 已有不一致的 metadata；拒绝改写源快照")
    return old is not None


def ingest(
    source: str | Path, metadata: str | Path, db: str | Path, *,
    paths: Sequence[str] | None = None, all_files: bool = False,
) -> dict[str, Any]:
    """Verify and append selected story txt files; select paths OR all_files.

    The returned file results contain stable file_id values. IngestError exposes
    completed results on failure, including files committed by this invocation.
    Even repeated files are rechecked against metadata before being reused.
    """
    if bool(paths) == bool(all_files):
        raise RawValidationError("必须显式选择 paths 或 all_files，且不能同时选择")
    record, inventory, digest = _metadata(metadata)
    selected = sorted(path for path in inventory if path.startswith(STORY_PREFIX) and path.endswith(".txt")) if all_files else list(dict.fromkeys(paths or ()))
    if not selected:
        raise RawValidationError("没有可导入的剧情 txt")
    for path in selected:
        _relative_path(path)
        if path not in inventory or not path.startswith(STORY_PREFIX) or not path.endswith(".txt"):
            raise RawValidationError(f"仅允许 metadata inventory 中的 story/*.txt: {path}")
    source = Path(source).absolute()
    if any(path.is_symlink() for path in (source, *source.parents)):
        raise RawValidationError("源目录路径不允许符号链接")
    source = source.resolve(strict=True)
    if not source.is_dir():
        raise RawValidationError(f"源目录不存在: {source}")
    db = Path(db).resolve()
    if db.is_relative_to(source):
        raise RawValidationError("数据库必须位于源目录之外")
    repo = record["repo"].removesuffix("/").removesuffix(".git")
    snapshot_id = _identity("snapshot", repo, record["commit"])
    completed = []
    with closing(_open_database(db)) as connection:
        _existing_snapshot(connection, snapshot_id, digest, record)
        for path in selected:
            try:
                entry = inventory[path]
                raw = _read_verified(source, entry)
                spans = _line_spans(raw)
                file_id = _identity("file", snapshot_id, path, entry["sha256"])
                names = []
                for number, start, end in spans:
                    line = raw[start:end]
                    if number == 1 and line.startswith(b"\xef\xbb\xbf"):
                        line = line[3:]
                    name = _display_name(line)
                    if name is not None:
                        names.append((file_id, number, name))
                with connection:
                    # Serialize writers before checking immutable provenance:
                    # another importer may have created this snapshot during I/O.
                    connection.execute("BEGIN IMMEDIATE")
                    if not _existing_snapshot(connection, snapshot_id, digest, record):
                        connection.execute("INSERT INTO snapshot VALUES (?, ?, ?, ?, ?, ?, ?)", (
                            snapshot_id, repo, record["commit"], record["commit_date"],
                            record["data_version"], digest, _json(record),
                        ))
                    existing = connection.execute("SELECT 1 FROM source_file WHERE file_id = ?", (file_id,)).fetchone() is not None
                    if not existing:
                        connection.execute("INSERT INTO source_file VALUES (?, ?, ?, ?, ?, ?, ?)", (
                            file_id, snapshot_id, path, entry["sha256"], len(raw), raw, len(spans),
                        ))
                        connection.executemany("INSERT INTO source_line VALUES (?, ?, ?, ?)", (
                            (file_id, number, start, end) for number, start, end in spans
                        ))
                        connection.executemany("INSERT INTO display_name_occurrence VALUES (?, ?, ?)", names)
                completed.append({"file_id": file_id, "path": path,
                                  "status": "existing" if existing else "inserted",
                                  "lines": len(spans), "display_names": len(names)})
            except (OSError, UnicodeError, sqlite3.Error, RawValidationError) as exc:
                raise IngestError(path, completed, exc) from exc
    return {"snapshot_id": snapshot_id, "files": completed,
            "inserted": sum(file["status"] == "inserted" for file in completed),
            "existing": sum(file["status"] == "existing" for file in completed)}


def query_lines(db: str | Path, file_id: str, start: int, end: int) -> dict[str, Any]:
    """Return inclusive 1-based line range, exact text including line endings.

    The end may exceed EOF; an empty file or a start after EOF returns no lines.
    Missing databases/files fail. This function opens the database read-only.
    """
    if type(start) is not int or type(end) is not int or start < 1 or end < start:
        raise RawValidationError("行范围必须满足 1 <= start <= end")
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _check_database(connection)
        file = connection.execute(
            "SELECT snapshot_id, path, sha256, size, line_count FROM source_file WHERE file_id = ?", (file_id,),
        ).fetchone()
        if file is None:
            raise RawValidationError(f"file_id 不存在: {file_id}")
        rows = connection.execute("""
            SELECT l.line_number, l.byte_start, l.byte_end,
                   substr(f.raw_bytes, l.byte_start + 1, l.byte_end - l.byte_start)
            FROM source_line AS l JOIN source_file AS f USING (file_id)
            WHERE l.file_id = ? AND l.line_number BETWEEN ? AND ? ORDER BY l.line_number
        """, (file_id, start, end)).fetchall()
        lines = [{"line_number": number, "byte_start": begin, "byte_end": finish,
                  "text": raw.decode("utf-8")} for number, begin, finish, raw in rows]
        return {"file_id": file_id, **dict(zip(
            ("snapshot_id", "path", "sha256", "size", "line_count"), file,
        )), "start": start, "end": end, "lines": lines,
                "text": "".join(line["text"] for line in lines)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="追加式原文 SQLite；逐文件原子导入，失败保留此前文件。")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("ingest", help="导入 metadata 清单内的剧情 txt")
    load.add_argument("--source", required=True, type=Path)
    load.add_argument("--metadata", required=True, type=Path)
    load.add_argument("--db", required=True, type=Path)
    selection = load.add_mutually_exclusive_group(required=True)
    selection.add_argument("--path", action="append", help="源目录内相对路径，可重复")
    selection.add_argument("--all", action="store_true", help="显式导入清单中的全部剧情 txt")
    lines = commands.add_parser("lines", help="按 file_id 查询含换行的原始行 JSON")
    lines.add_argument("--db", required=True, type=Path)
    lines.add_argument("--file-id", required=True)
    lines.add_argument("--start", required=True, type=int)
    lines.add_argument("--end", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "ingest":
            result = ingest(args.source, args.metadata, args.db, paths=args.path, all_files=args.all)
        else:
            result = query_lines(args.db, args.file_id, args.start, args.end)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (RawValidationError, OSError, sqlite3.Error) as exc:
        error = {"error": str(exc)}
        if isinstance(exc, IngestError):
            error.update({"failed_path": exc.failed_path, "completed_files": exc.completed,
                          "atomicity": "per-file; earlier files remain committed"})
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
