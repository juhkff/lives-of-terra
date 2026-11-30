"""Structured fields share immutable source versions with story originals."""

from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from lot import raw, structured
from lot.audit_raw import audit as audit_story


class StructuredTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.db = self.root / "records.sqlite3"
        self.metadata = self.root / "metadata.json"
        self.story = "zh_CN/gamedata/story/main.txt"
        self.files = {
            structured.TABLES[0]: '{"档案":{"stories":[{"storyText":"第一段\\n第二行","unlock":null},{"storyText":"补充","patch":["变体"]}],"~ /":"","flag":false}}'.encode(),
            structured.TABLES[1]: b'{"words":{"x":{"text":"voice","condition":[1,true,null]}}}',
            structured.TABLES[2]: b'{"legacy":{"text":"old voice","empty":{}}}',
            self.story: '[name="？？？"]正文\r\n'.encode(),
            "version.txt": b"fixture\n",
        }
        self.record = {"schema_version": 1, "repo": "https://example.invalid/source", "commit": "b" * 40,
                       "data_version": "fixture", "commit_date": "2026-11-16T16:02:03+08:00",
                       "fetched_at": "2026-11-30T09:52:47+00:00",
                       "data_version_file": {"path": "version.txt", "content": "fixture\n"}}
        self.write_source()

    def write_source(self):
        entries = []
        for path, content in self.files.items():
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            entries.append({"path": path, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()})
        self.record.update({"files": len(entries), "inventory": entries})
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")

    def test_sample_then_complete_and_repeat_preserve_stable_reference(self):
        pointer = "/档案/stories/0/storyText"
        sample = structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[0]], pointers=[pointer])
        self.assertFalse(sample["files"][0]["complete"])
        self.assertEqual(sample["added_fields"], 1)
        file_id = sample["files"][0]["file_id"]
        before = structured.query(self.db, file_id, pointer)
        self.assertEqual(before["value"], "第一段\n第二行")
        self.assertIn('\\n', before["raw_text"])
        self.assertEqual(self.files[structured.TABLES[0]][before["byte_start"]:before["byte_end"]].decode(), before["raw_text"])
        complete = structured.ingest(self.source, self.metadata, self.db, all_files=True)
        self.assertTrue(all(file["complete"] for file in complete["files"]))
        self.assertEqual(before, structured.query(self.db, file_id, pointer))
        again = structured.ingest(self.source, self.metadata, self.db, all_files=True)
        self.assertEqual(again["added_fields"], 0)
        self.assertEqual(structured.query(self.db, file_id, "/档案/~0 ~1")["value"], "")
        self.assertIsNone(structured.query(self.db, file_id, "/档案/stories/0/unlock")["value"])
        self.assertEqual(structured.query(self.db, file_id, "/档案/stories")["value"][1]["patch"], ["变体"])

    def test_query_uses_stored_bytes_after_checkout_is_unavailable(self):
        result = structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[1]])
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not open source")):
            queried = structured.query(self.db, result["files"][0]["file_id"], "/words/x")
        self.assertEqual(queried["value"], {"text": "voice", "condition": [1, True, None]})

    def test_new_source_version_keeps_old_field(self):
        old = structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[2]])
        old_id = old["files"][0]["file_id"]
        old_field = structured.query(self.db, old_id, "/legacy/text")
        self.record["commit"] = "c" * 40
        self.files[structured.TABLES[2]] = b'{"legacy":{"text":"new voice"}}'
        self.write_source()
        new = structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[2]])
        self.assertNotEqual(old_id, new["files"][0]["file_id"])
        self.assertEqual(structured.query(self.db, old_id, "/legacy/text"), old_field)

    def test_shared_story_interfaces_and_audit_ignore_json_scope(self):
        story = raw.ingest(self.source, self.metadata, self.db, paths=[self.story])
        structured.ingest(self.source, self.metadata, self.db, all_files=True)
        self.assertEqual(raw.query_lines(self.db, story["files"][0]["file_id"], 1, 1)["text"], self.files[self.story].decode())
        self.assertEqual(audit_story(self.source, self.metadata, self.db)["files"], 1)
        self.assertEqual(raw.ingest(self.source, self.metadata, self.db, paths=[self.story])["existing"], 1)

    def test_invalid_pointer_or_json_rolls_back_whole_file_and_keeps_previous_files(self):
        with self.assertRaises(raw.IngestError):
            structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[0]], pointers=["/missing"])
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM source_file").fetchone()[0], 0)
        self.files[structured.TABLES[1]] = b'{"duplicate":0,"duplicate":1}'
        self.write_source()
        with self.assertRaises(raw.IngestError) as caught:
            structured.ingest(self.source, self.metadata, self.db, all_files=True)
        self.assertEqual(len(caught.exception.completed), 1)
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT path FROM source_file").fetchall(), [(structured.TABLES[0],)])

    def test_database_failure_rolls_back_bytes_lines_and_index(self):
        with closing(raw._open_database(self.db)) as connection:
            structured._extension(connection)
            connection.executescript("CREATE TRIGGER fail_field BEFORE INSERT ON json_field BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;")
        with self.assertRaisesRegex(raw.IngestError, "fixture failure"):
            structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[2]])
        with closing(sqlite3.connect(self.db)) as connection:
            for table in ("snapshot", "source_file", "source_line", "json_document", "json_field"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_append_protection_in_default_connection(self):
        structured.ingest(self.source, self.metadata, self.db, all_files=True)
        with closing(sqlite3.connect(self.db)) as connection:
            for table in ("json_document", "json_field"):
                for statement in (f"DELETE FROM {table}", f"UPDATE {table} SET file_id = file_id",
                                  f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} LIMIT 1"):
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                        connection.execute(statement)
                    connection.rollback()

    def test_changed_source_and_conflicting_manifest_are_rejected(self):
        structured.ingest(self.source, self.metadata, self.db, all_files=True)
        (self.source / structured.TABLES[2]).write_bytes(b"null")
        with self.assertRaisesRegex(raw.IngestError, "metadata"):
            structured.ingest(self.source, self.metadata, self.db, paths=[structured.TABLES[2]])
        self.files[structured.TABLES[2]] = b"null"
        self.write_source()
        with self.assertRaisesRegex(raw.RawValidationError, "metadata"):
            structured.ingest(self.source, self.metadata, self.db, all_files=True)

    def test_selection_and_missing_query_do_not_create_database(self):
        with self.assertRaises(raw.RawValidationError):
            structured.ingest(self.source, self.metadata, self.db)
        with self.assertRaises(raw.RawValidationError):
            structured.ingest(self.source, self.metadata, self.db, paths=[self.story])
        with self.assertRaises(sqlite3.OperationalError):
            structured.query(self.db, "missing", "")
        self.assertFalse(self.db.exists())

    def test_cli_sample_and_exact_field_query(self):
        output = io.StringIO()
        args = ["ingest", "--source", str(self.source), "--metadata", str(self.metadata), "--db", str(self.db),
                "--path", structured.TABLES[1], "--pointer", "/words/x/text"]
        with redirect_stdout(output):
            self.assertEqual(structured.main(args), 0)
        file_id = json.loads(output.getvalue())["files"][0]["file_id"]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(structured.main(["field", "--db", str(self.db), "--file-id", file_id, "--pointer", "/words/x/text"]), 0)
        self.assertEqual(json.loads(output.getvalue())["value"], "voice")
        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(structured.main(["field", "--db", str(self.db), "--file-id", file_id, "--pointer", "/missing"]), 1)
        self.assertIn("尚未索引", error.getvalue())
