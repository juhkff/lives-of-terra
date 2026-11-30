"""Audit acceptance and rejection, using independent small source fixtures."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lot.audit_raw import audit
from lot.raw import RawValidationError, ingest


class AuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.db = self.root / "raw.sqlite3"
        self.metadata = self.root / "metadata.json"
        self.a = "zh_CN/gamedata/story/a.txt"
        self.b = "zh_CN/gamedata/story/b.txt"
        version = "zh_CN/gamedata/excel/data_version.txt"
        files = {self.a: '[name="未知", avatarId="npc"]中文\r\n\r\n'.encode(),
                 self.b: b"narration", version: b"fixture\n"}
        entries = []
        for path, raw in files.items():
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            entries.append({"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        record = {"schema_version": 1, "repo": "https://example.invalid/source", "commit": "a" * 40,
                  "data_version": "fixture", "commit_date": "2026-11-16T16:02:03+08:00",
                  "fetched_at": "2026-11-30T09:52:47+00:00", "files": len(entries), "inventory": entries,
                  "data_version_file": {"path": version, "content": "fixture\n"}}
        self.metadata.write_text(json.dumps(record), encoding="utf-8")

    def test_complete_snapshot_is_audited_without_changing_database(self):
        ingest(self.source, self.metadata, self.db, all_files=True)
        before = self.db.read_bytes()
        report = audit(self.source, self.metadata, self.db)
        self.assertEqual((report["files"], report["physical_lines"], report["display_name_occurrences"]), (2, 3, 1))
        self.assertEqual(self.db.read_bytes(), before)

    def test_incomplete_snapshot_is_rejected(self):
        ingest(self.source, self.metadata, self.db, paths=[self.a])
        with self.assertRaisesRegex(RawValidationError, "incomplete snapshot"):
            audit(self.source, self.metadata, self.db)

    def test_changed_source_is_rejected(self):
        ingest(self.source, self.metadata, self.db, all_files=True)
        (self.source / self.b).write_bytes(b"different")
        with self.assertRaisesRegex(RawValidationError, "source/DB byte mismatch"):
            audit(self.source, self.metadata, self.db)

    def test_corrupted_line_and_name_indexes_are_rejected(self):
        ingest(self.source, self.metadata, self.db, all_files=True)
        # Simulate damaged derived positions by explicitly removing protection
        # only in this throwaway fixture; the application never does this.
        with closing(sqlite3.connect(self.db)) as connection:
            connection.executescript("DROP TRIGGER source_line_no_update; DROP TRIGGER display_name_occurrence_no_update;")
            connection.execute("UPDATE source_line SET byte_start = 1 WHERE line_number = 1 AND byte_end > 10")
            connection.commit()
        with self.assertRaisesRegex(RawValidationError, "physical line mismatch"):
            audit(self.source, self.metadata, self.db)
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("UPDATE source_line SET byte_start = 0 WHERE byte_start = 1")
            connection.execute("UPDATE display_name_occurrence SET raw_name = 'wrong'")
            connection.commit()
        with self.assertRaisesRegex(RawValidationError, "display-name index mismatch"):
            audit(self.source, self.metadata, self.db)
