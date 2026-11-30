"""Raw-record fixtures only: no real corpus writes, imports or network calls."""

from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import lot.raw as raw_module
from lot.raw import IngestError, RawValidationError, ingest, main, query_lines


STORY = "zh_CN/gamedata/story/"
A = STORY + "obt/main/a.txt"
B = STORY + "activities/b.txt"
EMPTY = STORY + "obt/memory/empty.txt"
VERSION = "zh_CN/gamedata/excel/data_version.txt"


class RawTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.metadata = self.root / "fetch_meta.json"
        self.db = self.root / "records" / "raw.sqlite3"
        self.original = (
            '\ufeff[name=" ？？？ "] 中文\r\n'
            '\r\n'
            '[Character(name="char_002_amiya_1#7")]\n'
            '[name="阿米娅"] 最后没有换行'
        ).encode("utf-8")
        self.put(A, self.original)
        self.put(B, b"another story\n")
        self.put(EMPTY, b"")
        self.put(STORY + "index.json", b"{}")
        self.put(VERSION, b"fixture-version\n")
        self.put("README.md", b"Fixture\n")
        self.record = self.make_metadata()
        self.write_metadata()

    def put(self, relative, raw):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    def make_metadata(self, commit="a" * 40):
        entries = []
        for path in sorted(self.source.rglob("*")):
            if path.is_file():
                raw = path.read_bytes()
                entries.append({"path": path.relative_to(self.source).as_posix(),
                                "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        return {
            "schema_version": 1, "repo": "https://example.invalid/GameData",
            "commit": commit, "commit_date": "2026-11-16T16:02:03+08:00",
            "fetched_at": "2026-11-30T09:52:47+00:00", "data_version": "fixture-version",
            "data_version_file": {"path": VERSION, "content": "fixture-version\n"},
            "files": len(entries), "inventory": entries,
            "sparse_paths": ["zh_CN/gamedata/story", "zh_CN/gamedata/excel"],
        }

    def write_metadata(self, record=None):
        self.metadata.write_text(json.dumps(self.record if record is None else record), encoding="utf-8")

    def load(self, paths=None, **kwargs):
        return ingest(self.source, self.metadata, self.db,
                      paths=[A] if paths is None and not kwargs.get("all_files") else paths,
                      **kwargs)

    def counts(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("snapshot", "source_file", "source_line", "display_name_occurrence"))

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_blob_and_byte_spans_reconstruct_bom_crlf_blank_chinese_and_final_line(self):
        result = self.load()
        file_id = result["files"][0]["file_id"]
        queried = query_lines(self.db, file_id, 1, 100)
        self.assertEqual(queried["text"].encode("utf-8"), self.original)
        expected = [
            '\ufeff[name=" ？？？ "] 中文\r\n', '\r\n',
            '[Character(name="char_002_amiya_1#7")]\n',
            '[name="阿米娅"] 最后没有换行',
        ]
        self.assertEqual([line["text"] for line in queried["lines"]], expected)
        offset = 0
        for number, (line, text) in enumerate(zip(queried["lines"], expected), 1):
            self.assertEqual((line["line_number"], line["byte_start"], line["byte_end"]),
                             (number, offset, offset + len(text.encode("utf-8"))))
            offset = line["byte_end"]
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT raw_bytes FROM source_file").fetchone()[0], self.original)
            self.assertEqual(connection.execute("SELECT sum(byte_end-byte_start) FROM source_line").fetchone()[0], len(self.original))
            # The DB has exactly the four raw-record tables, and no person schema.
            self.assertEqual({row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                             {"snapshot", "source_file", "source_line", "display_name_occurrence"})
        middle = query_lines(self.db, file_id, 2, 3)
        self.assertEqual(middle["text"], "".join(expected[1:3]))

    def test_display_names_are_exact_values_and_never_portrait_identity(self):
        raw = (
            '[Character(name="char_empty")]\n'
            '[Character(name="char_002_amiya_1#7")]\n'
            '[name="？？？"] A\n'
            ' [name="indented"] B\n'
            '[name="  名字  "] C\n'
            '[name=""] D\n'
            '[name="escaped\\\"name"] E\n'
            '[name="back\\slash"] F\n'
            '[name="unterminated] G\n'
            '[Name="case"] H\n'
            '[name="？？？"] I\n'
            '\t[name= "凛冬" ] J\n'
            "[name='麦哲伦'] K\n"
            '[name="特蕾西娅", avatarId="npc_1296_tersia", isAvatarRight="FALSE"] L\n'
            "[name = '含\"双引号', avatarId='npc', count=2, enabled=false] M\n"
            '[name="未闭合"\n'
            '[name="额外属性未闭合", avatarId="npc"\n'
            '[name="错误属性", avatarId] N\n'
            '[name="尾逗号",] O\n'
            '[name="两个名字", name="歧义"] P\n'
            '[name="属性转义", avatarId="a\\b"] Q\n'
        ).encode("utf-8")
        self.put(A, raw)
        self.record = self.make_metadata()
        self.write_metadata()
        file_id = self.load()["files"][0]["file_id"]
        with closing(sqlite3.connect(self.db)) as connection:
            names = connection.execute("SELECT line_number, raw_name FROM display_name_occurrence ORDER BY line_number").fetchall()
        self.assertEqual(names, [(3, "？？？"), (4, "indented"), (5, "  名字  "), (6, ""),
                                 (10, "case"), (11, "？？？"), (12, "凛冬"), (13, "麦哲伦"),
                                 (14, "特蕾西娅"), (15, '含"双引号')])
        self.assertEqual(query_lines(self.db, file_id, 1, 100)["text"].encode("utf-8"), raw)

    def test_empty_and_newline_terminated_and_cr_only_files(self):
        cases = [(b"", []), (b"\n", ["\n"]), (b"a\n", ["a\n"]),
                 (b"a\r\n\r\n", ["a\r\n", "\r\n"]),
                 (b"a\rb\r", ["a\r", "b\r"]),
                 ("中文\u2028同一物理行".encode(), ["中文\u2028同一物理行"])]
        for number, (raw, expected) in enumerate(cases):
            with self.subTest(raw=raw):
                self.put(A, raw)
                self.record = self.make_metadata(commit=f"{number + 1:040x}")
                self.write_metadata()
                file_id = self.load()["files"][0]["file_id"]
                result = query_lines(self.db, file_id, 1, 100)
                self.assertEqual(result["line_count"], len(expected))
                self.assertEqual([line["text"] for line in result["lines"]], expected)
                self.assertEqual(result["text"].encode(), raw)
                self.assertEqual(query_lines(self.db, file_id, 100, 101)["lines"], [])

    def test_repeated_ingest_has_stable_ids_and_no_duplicate_rows(self):
        first = self.load([A, EMPTY])
        before = self.counts()
        second = self.load([A, A, EMPTY])
        self.assertEqual(self.counts(), before)
        self.assertEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual([file["file_id"] for file in first["files"]],
                         [file["file_id"] for file in second["files"]])
        self.assertEqual((first["inserted"], second["inserted"], second["existing"]), (2, 0, 2))
        # A re-verification time or inventory ordering is not a new source version.
        self.record["fetched_at"] = "2026-12-01T10:00:00+00:00"
        self.record["repo"] += ".git/"
        self.record["inventory"].reverse()
        self.write_metadata()
        self.assertEqual(self.load()["snapshot_id"], first["snapshot_id"])
        self.assertEqual(self.counts(), before)

    def test_stable_ids_are_independent_of_database_and_selection_order(self):
        first = self.load([A, B])
        other_db = self.root / "other.sqlite3"
        second = ingest(self.source, self.metadata, other_db, paths=[B, A])
        self.assertEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual({f["path"]: f["file_id"] for f in first["files"]},
                         {f["path"]: f["file_id"] for f in second["files"]})

    def test_new_commit_preserves_old_file_and_old_reference_even_if_same_content(self):
        first = self.load([A, B])
        old_a, old_b = [file["file_id"] for file in first["files"]]
        replacement = '[name="新显示名"] 新版本\n'.encode()
        self.put(A, replacement)
        self.record = self.make_metadata(commit="b" * 40)
        self.write_metadata()
        second = self.load([A, B])
        new_a, new_b = [file["file_id"] for file in second["files"]]
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertNotEqual(old_a, new_a)
        self.assertNotEqual(old_b, new_b)
        self.assertEqual(query_lines(self.db, old_a, 1, 100)["text"].encode(), self.original)
        self.assertEqual(query_lines(self.db, new_a, 1, 100)["text"].encode(), replacement)
        self.assertEqual(query_lines(self.db, old_b, 1, 1)["text"], "another story\n")
        self.assertEqual(self.counts()[:2], (2, 4))

    def test_changed_source_fails_on_size_and_hash_including_repeat_import(self):
        self.load()
        before = self.counts()
        for raw, message in [(b"changed", "大小"),
                             (b"x" * len(self.original), "SHA256")]:
            with self.subTest(message=message):
                self.put(A, raw)
                with self.assertRaisesRegex(IngestError, message):
                    self.load()
                self.assertEqual(self.counts(), before)

    def test_conflicting_metadata_for_same_repo_commit_cannot_extend_snapshot(self):
        self.load()
        before = self.counts()
        self.put(B, b"changed other story\n")
        self.record = self.make_metadata()
        self.write_metadata()
        with self.assertRaisesRegex(RawValidationError, "已有不一致"):
            self.load([B])
        self.assertEqual(self.counts(), before)

    def test_interleaved_conflicting_ingest_rechecks_snapshot_under_write_lock(self):
        other_source = self.root / "other-source"
        other_raw = b"concurrent source\n"
        other_path = other_source / B
        other_path.parent.mkdir(parents=True)
        other_path.write_bytes(other_raw)
        other_record = deepcopy(self.record)
        for entry in other_record["inventory"]:
            if entry["path"] == B:
                entry.update(size=len(other_raw), sha256=hashlib.sha256(other_raw).hexdigest())
        other_metadata = self.root / "other-metadata.json"
        other_metadata.write_text(json.dumps(other_record), encoding="utf-8")
        read_verified = raw_module._read_verified
        interleaved = []

        def read_after_other_import(source, entry):
            if not interleaved:
                interleaved.append(True)
                result = ingest(other_source, other_metadata, self.db, paths=[B])
                interleaved.append(result["files"][0]["file_id"])
            return read_verified(source, entry)

        with patch("lot.raw._read_verified", side_effect=read_after_other_import):
            with self.assertRaisesRegex(IngestError, "已有不一致") as raised:
                self.load([A])
        self.assertEqual(raised.exception.completed, [])
        self.assertEqual(self.counts(), (1, 1, 1, 0))
        self.assertEqual(query_lines(self.db, interleaved[1], 1, 1)["text"].encode(), other_raw)
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT path FROM source_file").fetchall(), [(B,)])

    def test_invalid_metadata_fails_before_creating_database(self):
        variants = []
        for key, value in [("schema_version", 2), ("schema_version", True), ("repo", ""),
                           ("repo", "\ud800"),
                           ("commit", "short"), ("commit", "z" * 40),
                           ("data_version", "wrong"), ("commit_date", "2026-11-30"),
                           ("fetched_at", "bad"), ("files", 999), ("inventory", {})]:
            changed = deepcopy(self.record)
            changed[key] = value
            variants.append(changed)
        for key in ("data_version", "data_version_file", "commit_date", "fetched_at", "inventory"):
            changed = deepcopy(self.record)
            del changed[key]
            variants.append(changed)
        for field, value in [("size", -1), ("size", True), ("sha256", "z" * 64),
                             ("sha256", "a"), ("path", "../outside.txt"), ("path", "\ud800")]:
            changed = deepcopy(self.record)
            changed["inventory"][0][field] = value
            variants.append(changed)
        for field, value in [("path", "missing-version.txt"),
                             ("content", "fixture-version\nchanged\n")]:
            changed = deepcopy(self.record)
            changed["data_version_file"][field] = value
            variants.append(changed)
        duplicate = deepcopy(self.record)
        duplicate["inventory"].append(duplicate["inventory"][0])
        duplicate["files"] += 1
        variants.append(duplicate)
        for number, record in enumerate(variants):
            with self.subTest(variant=number):
                self.write_metadata(record)
                with self.assertRaises(RawValidationError):
                    self.load()
                self.assertFalse(self.db.exists())
        self.metadata.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        with self.assertRaisesRegex(RawValidationError, "重复字段"):
            self.load()
        self.metadata.write_text("{invalid", encoding="utf-8")
        with self.assertRaisesRegex(RawValidationError, "无法读取"):
            self.load()

    def test_only_normalized_inventory_story_txt_paths_are_accepted(self):
        for relative in ("/absolute.txt", "../outside.txt", STORY + "obt/../a.txt",
                         STORY + "obt//a.txt", STORY + "./a.txt", A + "\0", A.replace("/", "\\"),
                         VERSION, "README.md", STORY + "index.json", STORY + "missing.txt"):
            with self.subTest(path=relative):
                with self.assertRaises(RawValidationError):
                    self.load([relative])
                self.assertFalse(self.db.exists())
        # Explicit whole-corpus selection includes empty txt, but not JSON/excel.
        result = self.load(all_files=True)
        self.assertEqual({file["path"] for file in result["files"]}, {A, B, EMPTY})

    def test_symlink_file_and_parent_and_source_are_rejected(self):
        original = self.source / A
        target = self.root / "outside.txt"
        target.write_bytes(self.original)
        original.unlink()
        original.symlink_to(target)
        with self.assertRaises(IngestError):
            self.load()
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        original.unlink()
        original.write_bytes(self.original)
        directory = original.parent
        moved = directory.with_name("moved")
        directory.rename(moved)
        directory.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(IngestError):
            self.load()
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        alias = self.root / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(RawValidationError, "符号链接"):
            ingest(alias, self.metadata, self.db, paths=[B])

    def test_nonregular_source_file_is_rejected_without_blocking(self):
        path = self.source / A
        path.unlink()
        os.mkfifo(path)
        with self.assertRaisesRegex(IngestError, "普通文件"):
            self.load()
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_invalid_utf8_leaves_no_half_file_and_preserves_earlier_commits(self):
        self.put(B, b"valid first line\ninvalid: \xff\n")
        self.record = self.make_metadata()
        self.write_metadata()
        with self.assertRaises(IngestError) as raised:
            self.load([A, B, EMPTY])
        self.assertEqual(raised.exception.failed_path, B)
        self.assertEqual([file["path"] for file in raised.exception.completed], [A])
        self.assertEqual(self.counts(), (1, 1, 4, 2))
        old = raised.exception.completed[0]["file_id"]
        self.assertEqual(query_lines(self.db, old, 1, 4)["text"].encode(), self.original)
        other_db = self.root / "invalid-first.sqlite3"
        with self.assertRaises(IngestError) as raised:
            ingest(self.source, self.metadata, other_db, paths=[B])
        self.assertEqual(raised.exception.completed, [])
        with closing(sqlite3.connect(other_db)) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM snapshot").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM source_file").fetchone()[0], 0)

    def test_database_insert_failure_rolls_back_file_bytes_lines_and_names(self):
        self.load([B])
        before = self.counts()
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("""CREATE TRIGGER fail_second_line BEFORE INSERT ON source_line
                WHEN NEW.line_number = 2 BEGIN SELECT RAISE(ABORT, 'injected line failure'); END""")
            connection.commit()
        with self.assertRaisesRegex(IngestError, "injected line failure"):
            self.load([A])
        self.assertEqual(self.counts(), before)
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_append_only_blocks_update_delete_and_replace_from_default_connection(self):
        self.load()
        before = self.counts()
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
            for table in ("snapshot", "source_file", "source_line", "display_name_occurrence"):
                with self.subTest(table=table):
                    column = connection.execute(f"PRAGMA table_info({table})").fetchone()[1]
                    for sql in (f"UPDATE {table} SET {column} = {column}",
                                f"DELETE FROM {table}",
                                f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}"):
                        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                            connection.execute(sql)
                        connection.rollback()
        self.assertEqual(self.counts(), before)

    def test_cli_ingest_and_query_return_exact_numbered_json(self):
        code, stdout, stderr = self.cli("ingest", "--source", str(self.source), "--metadata", str(self.metadata),
                                        "--db", str(self.db), "--path", A, "--path", EMPTY)
        self.assertEqual((code, stderr), (0, ""))
        result = json.loads(stdout)
        file_id = result["files"][0]["file_id"]
        code, stdout, stderr = self.cli("lines", "--db", str(self.db), "--file-id", file_id,
                                        "--start", "1", "--end", "2")
        self.assertEqual((code, stderr), (0, ""))
        lines = json.loads(stdout)
        self.assertEqual([line["line_number"] for line in lines["lines"]], [1, 2])
        self.assertEqual(lines["text"], '\ufeff[name=" ？？？ "] 中文\r\n\r\n')
        # Exercise the actual module entry without mocking parsing or handlers.
        root = Path(__file__).resolve().parents[1]
        process = subprocess.run([sys.executable, "-m", "lot.raw", "lines", "--db", str(self.db),
                                  "--file-id", file_id, "--start", "4", "--end", "4"],
                                 cwd=root, env={**os.environ, "PYTHONPATH": str(root / "pipeline"),
                                                "PYTHONDONTWRITEBYTECODE": "1"},
                                 capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(process.stdout)["text"], '[name="阿米娅"] 最后没有换行')

    def test_cli_failure_reports_previously_committed_files(self):
        self.put(B, b"\xff")
        self.record = self.make_metadata()
        self.write_metadata()
        code, stdout, stderr = self.cli("ingest", "--source", str(self.source), "--metadata", str(self.metadata),
                                        "--db", str(self.db), "--path", A, "--path", B)
        self.assertEqual((code, stdout), (1, ""))
        error = json.loads(stderr)
        self.assertEqual(error["failed_path"], B)
        self.assertEqual([file["path"] for file in error["completed_files"]], [A])
        self.assertIn("earlier files remain committed", error["atomicity"])
        self.assertEqual(self.counts(), (1, 1, 4, 2))

    def test_selection_must_be_explicit_and_query_errors_do_not_create_databases(self):
        with self.assertRaises(RawValidationError):
            ingest(self.source, self.metadata, self.db)
        with self.assertRaises(RawValidationError):
            self.load([A], all_files=True)
        with self.assertRaises(sqlite3.OperationalError):
            query_lines(self.db, "missing", 1, 5)
        self.assertFalse(self.db.exists())
        file_id = self.load()["files"][0]["file_id"]
        for start, end in ((0, 1), (2, 1), (True, 2)):
            with self.assertRaises(RawValidationError):
                query_lines(self.db, file_id, start, end)
        with self.assertRaisesRegex(RawValidationError, "不存在"):
            query_lines(self.db, "missing", 1, 5)
        code, _, stderr = self.cli("lines", "--db", str(self.db), "--file-id", "missing", "--start", "1", "--end", "5")
        self.assertEqual(code, 1)
        self.assertIn("不存在", json.loads(stderr)["error"])

    def test_database_cannot_be_source_file_or_an_unrelated_database(self):
        with self.assertRaisesRegex(RawValidationError, "源目录之外"):
            ingest(self.source, self.metadata, self.source / "raw.sqlite3", paths=[A])
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("CREATE TABLE unrelated (value TEXT)")
        with self.assertRaisesRegex(RawValidationError, "不支持"):
            self.load()
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [("unrelated",)])


if __name__ == "__main__":
    unittest.main()
