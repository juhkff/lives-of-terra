"""Behavioral audits against small temporary sources; no persistent imports."""

from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import lot.audit_structured as audit_module
from lot.audit_structured import audit, main
from lot.raw import RawValidationError, ingest as ingest_story
from lot.structured import PARSER_VERSION, TABLES, ingest


VERSION = "zh_CN/gamedata/excel/data_version.txt"
STORY = "zh_CN/gamedata/story/a.txt"


class StructuredAuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.metadata = self.root / "fetch_meta.json"
        self.db = self.root / "records.sqlite3"
        self.documents = {
            TABLES[0]: ('\ufeff{\r\n'
                        '"档案":{"stories":[{"title":"","text":"甲\\n乙",'
                        '"unlock":{"level":1,"enabled":true}}]},\n'
                        '"": [null, false, 1.25],\r'
                        '"~key/": {}\r\n}').encode("utf-8"),
            TABLES[1]: b'[{"voice":"\\u4e2d","when":null}, [], true, 1e2]\n',
            TABLES[2]: '{"": "旧 / ~", "same": "旧 / ~"}'.encode("utf-8"),
            VERSION: b"fixture-version\n",
            STORY: '[name="原名"] 剧情\n'.encode("utf-8"),
        }
        for relative, raw in self.documents.items():
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        self.record = {
            "schema_version": 1, "repo": "https://example.invalid/GameData.git/",
            "commit": "a" * 40, "commit_date": "2026-11-16T16:02:03+08:00",
            "fetched_at": "2026-11-30T09:52:47+00:00", "data_version": "fixture-version",
            "data_version_file": {"path": VERSION, "content": "fixture-version\n"},
            "files": len(self.documents),
            "inventory": [{"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                          for path, raw in sorted(self.documents.items())],
        }
        self.metadata.write_text(json.dumps(self.record, ensure_ascii=False), encoding="utf-8")

    def load(self, **kwargs):
        return ingest(self.source, self.metadata, self.db, all_files=True, **kwargs)

    def check(self):
        return audit(self.source, self.metadata, self.db)

    def alter(self, table, statement, parameters=()):
        # Only corrupt disposable fixture DBs; production append guards stay intact.
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute(f"DROP TRIGGER {table}_no_update")
            connection.execute(statement, parameters)

    def file_id(self, path=TABLES[0]):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute("SELECT file_id FROM source_file WHERE path = ?", (path,)).fetchone()[0]

    def cli(self, db=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--source", str(self.source), "--metadata", str(self.metadata),
                         "--db", str(self.db if db is None else db)])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_complete_audit_reports_all_nodes_and_never_changes_inputs_or_db(self):
        self.load()
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                  for path in [self.db, self.metadata, *(self.source / path for path in self.documents)]}
        directory_before = sorted(self.root.iterdir())
        connect = sqlite3.connect
        with patch.object(audit_module.sqlite3, "connect", wraps=connect) as observed:
            result = self.check()
        observed.assert_called_once_with(self.db.resolve().as_uri() + "?mode=ro", uri=True)
        self.assertEqual(result["files"], 3)
        self.assertEqual(result["total_nodes"], 24)
        self.assertEqual([table["nodes"] for table in result["tables"]], [14, 7, 3])
        self.assertEqual([table["path"] for table in result["tables"]], list(TABLES))
        self.assertEqual(result["bytes"], sum(len(self.documents[path]) for path in TABLES))
        self.assertEqual(result["physical_lines"], 7)
        self.assertEqual(result["parser_version"], PARSER_VERSION)
        self.assertEqual(result["commit"], "a" * 40)
        self.assertEqual(result["integrity_check"], "ok")
        self.assertEqual(result["foreign_key_check"], "ok")
        self.assertIn("independent json.loads", result["pointer_type_value_check"])
        self.assertIn("reuses importer parser", result["byte_span_check"])
        for path, original in before.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)
        self.assertEqual(sorted(self.root.iterdir()), directory_before)

    def test_sample_only_indexes_fail_then_full_completion_passes(self):
        samples = self.load(pointers=[""])
        self.assertEqual(samples["added_fields"], 3)
        with self.assertRaisesRegex(RawValidationError, "字段索引不完整.*样本索引须先完成全量导入"):
            self.check()
        self.assertEqual(self.load()["added_fields"], 21)
        self.assertEqual(self.check()["total_nodes"], 24)

    def test_missing_source_table_is_not_a_complete_snapshot(self):
        ingest(self.source, self.metadata, self.db, paths=[TABLES[0]])
        with self.assertRaisesRegex(RawValidationError, "结构化快照不完整"):
            self.check()

    def test_missing_table_in_metadata_fails_even_if_remaining_files_are_complete(self):
        self.load()
        self.record["inventory"] = [entry for entry in self.record["inventory"] if entry["path"] != TABLES[2]]
        self.record["files"] -= 1
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")
        with self.assertRaisesRegex(RawValidationError, "metadata 缺少结构化来源三表"):
            self.check()

    def test_story_other_snapshot_and_other_parser_versions_may_coexist(self):
        self.load()
        ingest_story(self.source, self.metadata, self.db, paths=[STORY])
        other = deepcopy(self.record)
        other["commit"] = "b" * 40
        other_path = self.root / "other_meta.json"
        other_path.write_text(json.dumps(other), encoding="utf-8")
        ingest(self.source, other_path, self.db, all_files=True)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("INSERT INTO json_document VALUES (?, 'older-parser', 1)", (self.file_id(),))
            connection.execute("INSERT INTO json_field VALUES ('older-field', ?, 'older-parser', '', 'object', 3, 4)",
                               (self.file_id(),))
        self.assertEqual(self.check()["total_nodes"], 24)

    def test_reverification_time_and_inventory_order_do_not_change_provenance(self):
        self.load()
        self.record["fetched_at"] = "2026-12-01T00:00:00+00:00"
        self.record["inventory"].reverse()
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")
        self.assertEqual(self.check()["files"], 3)

    def test_source_byte_change_is_rejected_even_at_equal_size(self):
        self.load()
        path = self.source / TABLES[1]
        path.write_bytes(path.read_bytes().replace(b"1e2", b"2e2"))
        with self.assertRaisesRegex(RawValidationError, "源文件校验失败.*SHA256"):
            self.check()

    def test_stored_byte_change_is_rejected(self):
        self.load()
        original = self.documents[TABLES[1]]
        self.alter("source_file", "UPDATE source_file SET raw_bytes = ? WHERE path = ?",
                   (original.replace(b"1e2", b"2e2"), TABLES[1]))
        with self.assertRaisesRegex(RawValidationError, "库内原始文件.*SHA256"):
            self.check()

    def test_changed_snapshot_and_embedded_metadata_provenance_are_rejected(self):
        for column, value in (("data_version", "tampered"), ("metadata_json", "{}")):
            with self.subTest(column=column):
                db = self.root / (column + ".sqlite3")
                ingest(self.source, self.metadata, db, all_files=True)
                with closing(sqlite3.connect(db)) as connection, connection:
                    connection.execute("DROP TRIGGER snapshot_no_update")
                    connection.execute(f"UPDATE snapshot SET {column} = ?", (value,))
                with self.assertRaisesRegex(RawValidationError, "快照"):
                    audit(self.source, self.metadata, db)

    def test_document_node_count_must_match_independent_tree(self):
        self.load()
        self.alter("json_document", "UPDATE json_document SET node_count = node_count + 1")
        with self.assertRaisesRegex(RawValidationError, "节点总数与独立遍历不一致"):
            self.check()

    def test_current_parser_version_is_required(self):
        self.load()
        self.alter("json_document", "UPDATE json_document SET parser_version = 'older'")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("DROP TRIGGER json_field_no_update")
            connection.execute("UPDATE json_field SET parser_version = 'older'")
        with self.assertRaisesRegex(RawValidationError, "缺少当前解析版本"):
            self.check()

    def test_wrong_pointer_is_rejected_with_unchanged_node_count(self):
        self.load()
        self.alter("json_field", "UPDATE json_field SET pointer = '/nonexistent' WHERE file_id = ? AND pointer = '/'",
                   (self.file_id(TABLES[2]),))
        with self.assertRaisesRegex(RawValidationError, "地址覆盖不一致"):
            self.check()

    def test_boolean_cannot_be_mislabeled_as_number(self):
        self.load()
        self.alter("json_field", "UPDATE json_field SET json_type = 'number' WHERE pointer = '/档案/stories/0/unlock/enabled'")
        with self.assertRaisesRegex(RawValidationError, "字段类型与独立遍历不一致"):
            self.check()

    def test_wrong_literal_value_fails_independent_decode(self):
        self.load()
        with closing(sqlite3.connect(self.db)) as connection:
            false_span = connection.execute("SELECT byte_start, byte_end FROM json_field WHERE pointer = '//1'").fetchone()
        self.alter("json_field", "UPDATE json_field SET byte_start = ?, byte_end = ? "
                   "WHERE pointer = '/档案/stories/0/unlock/enabled'", false_span)
        with self.assertRaisesRegex(RawValidationError, "原始字面值与独立遍历值不一致"):
            self.check()

    def test_equal_value_at_wrong_occurrence_fails_exact_span_check(self):
        self.load()
        file_id = self.file_id(TABLES[2])
        with closing(sqlite3.connect(self.db)) as connection:
            same_span = connection.execute("SELECT byte_start, byte_end FROM json_field WHERE file_id = ? AND pointer = '/same'",
                                           (file_id,)).fetchone()
        self.alter("json_field", "UPDATE json_field SET byte_start = ?, byte_end = ? WHERE file_id = ? AND pointer = '/'",
                   (*same_span, file_id))
        with self.assertRaisesRegex(RawValidationError, "字段字节区间与解析器复核不一致"):
            self.check()

    def test_physical_line_offsets_must_equal_real_splitlines(self):
        self.load()
        self.alter("source_line", "UPDATE source_line SET byte_start = byte_start + 1 WHERE file_id = ? AND line_number = 1",
                   (self.file_id(),))
        with self.assertRaisesRegex(RawValidationError, "物理行数量或字节区间不一致"):
            self.check()

    def test_foreign_key_violations_fail_audit(self):
        self.load()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("INSERT INTO source_line VALUES ('missing-file', 1, 0, 1)")
        with self.assertRaisesRegex(RawValidationError, "foreign_key_check 外键检查失败"):
            self.check()

    def test_cli_emits_compact_json_and_missing_database_is_not_created(self):
        self.load()
        code, stdout, stderr = self.cli()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(len(stdout.splitlines()), 1)
        self.assertEqual(json.loads(stdout)["total_nodes"], 24)
        missing = self.root / "missing.sqlite3"
        code, stdout, stderr = self.cli(db=missing)
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("结构化原文验收失败", stderr)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
