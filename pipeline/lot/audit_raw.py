"""Read-only whole-snapshot audit against the source manifest and raw bytes."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from time import monotonic

from .raw import RawValidationError, STORY_PREFIX, _check_database, _metadata


_NAME_START = re.compile(rb"^[ \t]*\[name[ \t]*=", re.IGNORECASE)
_LITERAL = re.compile(rb'''^[ \t]*\[name[ \t]*=[ \t]*(?:"([^"\\\r\n]*)"|'([^'\\\r\n]*)')''', re.IGNORECASE)


def audit(source: str | Path, metadata: str | Path, db: str | Path) -> dict:
    """Compare a complete story snapshot, including every line and name value.

    Source verification must precede import. Name candidates are checked with a
    separate literal-prefix reader, so unsupported syntax produces a mismatch
    requiring review. This is an audit of the current source grammar, not a
    promise to understand future syntax. Other snapshots in the DB are retained.
    """
    started = monotonic()
    record, inventory, digest = _metadata(metadata)
    expected = {path: entry for path, entry in inventory.items()
                if path.startswith(STORY_PREFIX) and path.endswith(".txt")}
    root = Path(source).resolve(strict=True)
    normalized_repo = record["repo"].removesuffix("/").removesuffix(".git")
    total_bytes = total_lines = total_names = 0
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _check_database(connection)
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RawValidationError("SQLite integrity_check failed")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise RawValidationError("SQLite foreign_key_check failed")
        snapshot = connection.execute(
            "SELECT snapshot_id, inventory_sha256, data_version, commit_date FROM snapshot WHERE repo = ? AND source_commit = ?",
            (normalized_repo, record["commit"]),
        ).fetchone()
        if snapshot is None or snapshot[1:] != (digest, record["data_version"], record["commit_date"]):
            raise RawValidationError("snapshot provenance does not match metadata")
        rows = connection.execute(
            "SELECT file_id, path, sha256, size, raw_bytes, line_count FROM source_file WHERE snapshot_id = ? AND path GLOB ? ORDER BY path",
            (snapshot[0], STORY_PREFIX + "*.txt"),
        )
        seen = set()
        for file_id, path, sha256, size, raw, count in rows:
            entry = expected.get(path)
            if entry is None or path in seen:
                raise RawValidationError(f"unexpected file: {path}")
            seen.add(path)
            if (sha256, size) != (entry["sha256"], entry["size"]) or hashlib.sha256(raw).hexdigest() != sha256:
                raise RawValidationError(f"file hash/size mismatch: {path}")
            if len(raw) != size or raw != (root / path).read_bytes():
                raise RawValidationError(f"source/DB byte mismatch: {path}")
            physical = raw.splitlines(keepends=True)
            actual_lines = connection.execute(
                "SELECT line_number, byte_start, byte_end FROM source_line WHERE file_id = ? ORDER BY line_number", (file_id,),
            ).fetchall()
            offset = 0
            expected_lines = []
            expected_names = []
            for number, line in enumerate(physical, 1):
                expected_lines.append((number, offset, offset + len(line)))
                offset += len(line)
                label_line = line.removeprefix(b"\xef\xbb\xbf") if number == 1 else line
                if _NAME_START.match(label_line):
                    match = _LITERAL.match(label_line)
                    if match is None:
                        raise RawValidationError(f"name syntax requires review: {path}:{number}")
                    value = match[1] if match[1] is not None else match[2]
                    expected_names.append((number, value.decode("utf-8")))
            actual_names = connection.execute(
                "SELECT line_number, raw_name FROM display_name_occurrence WHERE file_id = ? ORDER BY line_number", (file_id,),
            ).fetchall()
            if count != len(physical) or offset != size or actual_lines != expected_lines:
                raise RawValidationError(f"physical line mismatch: {path}")
            if actual_names != expected_names:
                raise RawValidationError(f"display-name index mismatch: {path}")
            total_bytes += size
            total_lines += count
            total_names += len(actual_names)
        if seen != set(expected):
            raise RawValidationError(f"incomplete snapshot: {len(seen)} / {len(expected)} files")
    return {"commit": record["commit"], "snapshot_id": snapshot[0], "files": len(seen),
            "bytes": total_bytes, "physical_lines": total_lines,
            "display_name_occurrences": total_names, "integrity_check": "ok",
            "foreign_key_check": "ok", "elapsed_seconds": round(monotonic() - started, 3)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读核对整份剧情原文库、源字节、所有行和显示名位置")
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(audit(args.source, args.metadata, args.db), ensure_ascii=False, indent=2))
        return 0
    except (RawValidationError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f"原文验收失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
