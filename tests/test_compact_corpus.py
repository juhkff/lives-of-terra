"""Small pinned-SHA fixtures; never scan real data, use network, or change rules."""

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

from lot import compact, compact_corpus as corpus, raw


A = raw.STORY_PREFIX + "obt/main/a.txt"
B = raw.STORY_PREFIX + "activities/b.txt"
EMPTY = raw.STORY_PREFIX + "obt/memory/empty.txt"
VERSION_PATH = "zh_CN/gamedata/excel/data_version.txt"


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.db = self.root / "raw.sqlite3"
        self.out = self.root / "output"
        self.contents = {
            A: ('\ufeff [Name = " ？？？ ", avatarId="char_empty"] 全部<color=#fff>正文</color>\r\n'
                '[Decision(options="甲;乙", values="1;2")]\r'
                '[Predicate(references="1")]\n'
                '[name=""] 空署名\n'
                '无署名\u2028同一物理行\v不拆分\n'
                '[Mystery(foo="中文")]\n'
                '[Mystery(foo="中文")]\n'
                '[Predicate(references="2", future="x")]\n'
                '[Decision(options="未闭合)]\n'
                '\t\n'
                '[Delay(time=1)]\n'
                '[Character(name="char_empty")]\n'
                '[name=\'末尾\'] 无换行正文').encode("utf-8"),
            B: b"\r\nplain\rtext\n",
            EMPTY: b"",
            raw.STORY_PREFIX + "index.json": b"{}",
            VERSION_PATH: b"fixture\n",
        }
        entries = []
        for relative, content in sorted(self.contents.items()):
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            entries.append({"path": relative, "size": len(content),
                            "sha256": hashlib.sha256(content).hexdigest()})
        self.metadata = self.root / "metadata.json"
        self.record = {"schema_version": 1, "repo": "https://example.invalid/Corpus.git",
                       "commit": corpus.COMMIT, "commit_date": "2026-11-30T00:00:00+00:00",
                       "fetched_at": "2026-12-04T00:00:00+00:00", "data_version": "fixture",
                       "data_version_file": {"path": VERSION_PATH, "content": "fixture\n"},
                       "files": len(entries), "inventory": entries}
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")

    def ingest(self, paths=None):
        return raw.ingest(self.source, self.metadata, self.db,
                          paths=paths, all_files=paths is None)

    def read(self, name, output=None):
        return json.loads(((output or self.out) / name).read_bytes())

    def jsonl(self, name):
        return [json.loads(line) for line in (self.out / name).read_bytes().split(b"\n") if line]

    def mutate_db(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as connection:
            triggers = connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
            for (name,) in triggers:
                connection.execute(f'DROP TRIGGER "{name}"')
            connection.execute(sql, args)
            connection.commit()

    def rewrite(self, name, value, *, jsonl=False, rehash=False):
        payload = b"".join(corpus._bytes(row) for row in value) if jsonl else corpus._bytes(value)
        (self.out / name).write_bytes(payload)
        if rehash:
            manifest = self.read("manifest.json")
            for entry in manifest["artifacts"]:
                if entry["path"] == name:
                    entry.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
            (self.out / "manifest.json").write_bytes(corpus._bytes(manifest))

    def exported(self):
        self.ingest()
        corpus.export_corpus(self.db, self.out)
        return next(row["output"] for row in self.jsonl("index.jsonl") if row["path"] == A)

    def test_scan_complete_inventory_counts_unknowns_controls_and_bounded_locations(self):
        self.ingest()
        before = self.db.read_bytes()
        result = corpus.scan(self.db, self.out)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(result["files"], 3)
        self.assertEqual(result["selection"], "full")
        self.assertEqual(result["inventory_story_files"], 3)
        self.assertEqual(result["stats"]["source_lines"], 16)
        self.assertEqual(result["stats"]["unknown_lines"], 4)
        self.assertEqual(result["kind_counts"]["dialogue"], 3)
        self.assertEqual(result["command_counts"]["mystery"], 2)
        self.assertEqual(sum(result["issue_counts"].values()), 4)
        self.assertFalse((self.out / "manifest.json").exists())
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"summary.json", "files.jsonl", "issues.jsonl", "controls.jsonl"})
        issues = self.jsonl("issues.jsonl")
        self.assertEqual(len(issues), 4)
        self.assertEqual(issues[0]["category"], issues[1]["category"])
        self.assertEqual([i["line_start"] for i in issues], [6, 7, 8, 9])
        for issue in issues:
            self.assertEqual(issue["path"], A)
            self.assertEqual(issue["review_status"], "needs_review")
            self.assertEqual(issue["raw_text"].encode(), self.contents[A][issue["byte_start"]:issue["byte_end"]])
            self.assertNotIn("第 ", issue["reason"])
        controls = self.jsonl("controls.jsonl")
        self.assertEqual([c["command"] for c in controls], ["decision", "predicate", "predicate", "decision"])
        self.assertEqual(controls[2]["attributes"], {"references": "2", "future": "x"})
        self.assertEqual(controls[2]["kind"], "unknown")
        self.assertIsNotNone(controls[3]["parse_error"])
        self.assertTrue(all(c["branches_executed"] is False for c in controls))
        self.assertTrue(all(len(values) <= 3 for group in result["representatives"].values()
                            for values in group.values()))

    def test_export_reconstructs_all_bytes_and_audit_never_calls_converter(self):
        relative = self.exported()
        before_db = self.db.read_bytes()
        before_output = {p.relative_to(self.out).as_posix(): p.read_bytes()
                         for p in self.out.rglob("*") if p.is_file()}
        document = self.read(relative)
        self.assertEqual("".join(s["raw_text"] for s in document["segments"]).encode(), self.contents[A])
        first = document["segments"][0]
        self.assertEqual(first["speaker"], " ？？？ ")
        self.assertEqual(first["text"], " 全部<color=#fff>正文</color>")
        self.assertEqual(first["source"]["file_id"], document["source"]["file_id"])
        self.assertEqual(document["segments"][3]["speaker"], "")
        self.assertEqual(document["segments"][-1]["text"], " 无换行正文")
        self.assertTrue(all(s["review_status"] == "needs_review" for s in document["segments"]
                            if s["kind"] == "unknown"))
        with patch.object(compact, "convert_story", side_effect=AssertionError("audit must not convert")):
            report = corpus.audit(self.db, self.out)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["segments"], 16)
        self.assertEqual(report["unknown_lines"], 4)
        self.assertEqual(report["controls"], 4)
        self.assertEqual(self.db.read_bytes(), before_db)
        self.assertEqual(before_output, {p.relative_to(self.out).as_posix(): p.read_bytes()
                                        for p in self.out.rglob("*") if p.is_file()})

    def test_two_exports_are_byte_identical_and_paths_are_sorted_deduplicated(self):
        self.ingest()
        other = self.root / "second"
        corpus.export_corpus(self.db, self.out, paths=[B, A, A, EMPTY])
        corpus.export_corpus(self.db, other, paths=[EMPTY, B, A])
        first = {p.relative_to(self.out): p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        second = {p.relative_to(other): p.read_bytes() for p in other.rglob("*") if p.is_file()}
        self.assertEqual(first, second)
        manifest = self.read("manifest.json")
        self.assertEqual(manifest["selected_paths"], sorted([A, B, EMPTY]))
        self.assertEqual(manifest["selection"], "subset")
        self.assertEqual(corpus.audit(self.db, other)["files"], 3)
        self.assertEqual(set(manifest["code_sha256"]),
                         {"compact.py", "compact_corpus.py", "compact_samples.py", "raw.py"})
        self.assertNotIn("elapsed", self.read("summary.json"))

    def test_auxiliary_role_is_explicit_filename_based_and_audited_in_all_artifacts(self):
        auxiliary = raw.STORY_PREFIX + "obt/avg_segment_report.txt"
        auxiliary_raw = b'[Mystery()]\n[Predicate(references="report-only")]\n'
        path = self.source / auxiliary
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(auxiliary_raw)
        self.record["inventory"].append({"path": auxiliary, "size": len(auxiliary_raw),
                                         "sha256": hashlib.sha256(auxiliary_raw).hexdigest()})
        self.record["files"] += 1
        # Merely mentioning the report/resource name must not determine a role.
        ordinary_raw = b'[Character(name="avg_segment_report.txt")]\n'
        (self.source / B).write_bytes(ordinary_raw)
        for entry in self.record["inventory"]:
            if entry["path"] == B:
                entry.update(size=len(ordinary_raw), sha256=hashlib.sha256(ordinary_raw).hexdigest())
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")
        self.ingest()
        summary = corpus.export_corpus(self.db, self.out)
        self.assertEqual(summary["source_role_counts"],
                         {"story_or_related_text": 3, "auxiliary_report": 1})
        self.assertEqual(summary["source_role_unknown_counts"],
                         {"story_or_related_text": 4, "auxiliary_report": 1})
        self.assertIn("不含对白署名前缀", summary["reading_chars_note"])
        for name in ("issues.jsonl", "controls.jsonl", "index.jsonl"):
            records = self.jsonl(name)
            self.assertTrue(any(row["path"] == auxiliary for row in records))
            self.assertTrue(all(row["source_role"] == ("auxiliary_report" if row["path"] == auxiliary
                                else "story_or_related_text") for row in records))
        self.assertTrue(all(file["source"]["source_role"] == (
                            "auxiliary_report" if file["source"]["path"] == auxiliary
                            else "story_or_related_text") for file in self.jsonl("files.jsonl")))
        self.assertEqual(corpus.audit(self.db, self.out)["files"], 4)
        # Updating the outer hash must not disguise a forged source role.
        relative = next(row["output"] for row in self.jsonl("index.jsonl") if row["path"] == auxiliary)
        document = self.read(relative)
        document["source"]["source_role"] = "story_or_related_text"
        self.rewrite(relative, document, rehash=True)
        with self.assertRaisesRegex(raw.RawValidationError, "source"):
            corpus.audit(self.db, self.out)

    def test_full_scan_and_export_reject_partial_database_but_subset_is_explicit(self):
        self.ingest(paths=[A])
        for operation, name in ((corpus.scan, "scan"), (corpus.export_corpus, "export")):
            out = self.root / name
            with self.assertRaisesRegex(raw.RawValidationError, "缺少剧情"):
                operation(self.db, out)
            self.assertTrue(out.is_dir())
            self.assertFalse((out / "manifest.json").exists())
        result = corpus.export_corpus(self.db, self.out, paths=[A])
        self.assertEqual(result["files"], 1)
        self.assertEqual(result["inventory_story_files"], 3)
        self.assertEqual(corpus.audit(self.db, self.out)["selection"], "subset")

    def test_existing_output_is_never_reused_even_empty_or_failed(self):
        self.ingest()
        self.out.mkdir()
        for operation in (corpus.scan, corpus.export_corpus):
            with self.assertRaises(FileExistsError):
                operation(self.db, self.out)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_wrong_pinned_commit_and_missing_db_fail_without_success_marker(self):
        self.record["commit"] = "a" * 40
        self.metadata.write_text(json.dumps(self.record), encoding="utf-8")
        self.ingest()
        with self.assertRaisesRegex(raw.RawValidationError, "固定提交"):
            corpus.export_corpus(self.db, self.out)
        self.assertFalse((self.out / "manifest.json").exists())
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            corpus.scan(missing, self.root / "missing-output")
        self.assertFalse(missing.exists())

    def test_rejects_empty_invalid_and_nonstory_selections(self):
        self.ingest()
        for n, paths in enumerate(([], ["../bad.txt"], [VERSION_PATH], [raw.STORY_PREFIX + "absent.txt"])):
            with self.subTest(paths=paths), self.assertRaises(raw.RawValidationError):
                corpus.scan(self.db, self.root / f"bad-selection-{n}", paths=paths)

    def test_metadata_corruption_is_detected_not_treated_as_completeness(self):
        self.ingest()
        original = json.dumps(self.record)
        variants = []
        value = deepcopy(self.record)
        value["inventory"].append(deepcopy(value["inventory"][0]))
        value["files"] += 1
        variants.append(json.dumps(value))
        value = deepcopy(self.record)
        value["inventory"][0]["sha256"] = "0" * 64
        variants.append(json.dumps(value))
        value = deepcopy(self.record)
        value["commit"] = "a" * 40
        variants.append(json.dumps(value))
        value = deepcopy(self.record)
        value["files"] = 99
        variants.append(json.dumps(value))
        variants.append(original[:-1] + ', "files": 5}')
        for n, text in enumerate(variants):
            self.mutate_db("UPDATE snapshot SET metadata_json=?", (text,))
            with self.subTest(n=n), self.assertRaises(raw.RawValidationError):
                corpus.scan(self.db, self.root / f"bad-metadata-{n}")
        self.mutate_db("UPDATE snapshot SET metadata_json=?", (original,))
        self.assertEqual(corpus.scan(self.db, self.out)["files"], 3)

    def test_wrong_physical_line_index_is_detected_even_when_conversion_matches_it(self):
        self.ingest()
        self.mutate_db("UPDATE source_line SET byte_end=byte_end-1 WHERE line_number=1 AND file_id IN "
                       "(SELECT file_id FROM source_file WHERE path=?)", (A,))
        with self.assertRaisesRegex(raw.RawValidationError, "物理行索引"):
            corpus.export_corpus(self.db, self.out)
        self.assertFalse((self.out / "manifest.json").exists())

    def test_bad_file_id_size_or_hash_fails(self):
        self.ingest()
        file_id = raw._identity("file", raw._identity("snapshot", "https://example.invalid/Corpus", corpus.COMMIT),
                                A, hashlib.sha256(self.contents[A]).hexdigest())
        self.mutate_db("UPDATE source_file SET sha256=? WHERE path=?", ("0" * 64, A))
        with self.assertRaisesRegex(raw.RawValidationError, "SHA256"):
            corpus.scan(self.db, self.root / "bad-sha")
        self.mutate_db("UPDATE source_file SET sha256=? WHERE path=?", (hashlib.sha256(self.contents[A]).hexdigest(), A))
        self.mutate_db("UPDATE source_file SET file_id=? WHERE path=?", ("file_bad", A))
        with self.assertRaisesRegex(raw.RawValidationError, "stable file ID"):
            corpus.scan(self.db, self.out)
        self.assertTrue(file_id.startswith("file_"))

    def test_converter_omission_and_body_truncation_fail_without_manifest(self):
        self.ingest()
        real = compact.convert_story
        for n, mutate in enumerate((lambda r: r["segments"].pop(),
                                    lambda r: r["segments"][0].update(text="全部"),
                                    lambda r: r["segments"][0].update(speaker="猜测身份"),
                                    lambda r: r["segments"][0].update(byte_end=1))):
            def broken(content, **kwargs):
                result = real(content, **kwargs)
                if content == self.contents[A]:
                    mutate(result)
                return result
            out = self.root / f"broken-{n}"
            with self.subTest(n=n), patch.object(compact, "convert_story", side_effect=broken), \
                    self.assertRaises(raw.RawValidationError):
                corpus.export_corpus(self.db, out)
            self.assertTrue(out.is_dir())
            self.assertFalse((out / "manifest.json").exists())

    def test_mid_export_failure_keeps_incomplete_files_and_no_manifest(self):
        self.ingest()
        real = compact.convert_story
        def broken(content, **kwargs):
            if content == self.contents[A]:
                raise raw.RawValidationError("deliberate later failure")
            return real(content, **kwargs)
        with patch.object(compact, "convert_story", side_effect=broken), \
                self.assertRaisesRegex(raw.RawValidationError, "later failure"):
            corpus.export_corpus(self.db, self.out)
        self.assertTrue(list((self.out / "stories").glob("*.json")))
        self.assertFalse((self.out / "manifest.json").exists())
        with self.assertRaises(OSError):
            corpus.audit(self.db, self.out)

    def test_failed_completion_marker_publish_cannot_leave_success_manifest(self):
        self.ingest()
        original = Path.rename
        def fail_pending(path, target):
            if path.name == ".manifest.pending":
                raise OSError("deliberate manifest publish failure")
            return original(path, target)
        with patch.object(Path, "rename", fail_pending), self.assertRaisesRegex(OSError, "publish failure"):
            corpus.export_corpus(self.db, self.out)
        self.assertTrue((self.out / "index.jsonl").is_file())
        self.assertTrue((self.out / ".manifest.pending").is_file())
        self.assertFalse((self.out / "manifest.json").exists())
        with self.assertRaises(OSError):
            corpus.audit(self.db, self.out)

    def test_scan_uses_one_database_snapshot_while_another_connection_changes_index(self):
        self.ingest()
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        real = compact.convert_story
        modified = []
        def concurrently_change(content, **kwargs):
            if not modified:
                # B is first in sorted order. Delete a later file's line after
                # the reader pins its snapshot, and commit in a separate writer.
                self.mutate_db("DELETE FROM source_line WHERE line_number=1 AND file_id IN "
                               "(SELECT file_id FROM source_file WHERE path=?)", (A,))
                modified.append(True)
            return real(content, **kwargs)
        with patch.object(compact, "convert_story", side_effect=concurrently_change):
            self.assertEqual(corpus.scan(self.db, self.out)["files"], 3)
        self.assertTrue(modified)
        with self.assertRaisesRegex(raw.RawValidationError, "物理行索引"):
            corpus.scan(self.db, self.root / "after-concurrent-change")

    def test_audit_catches_hash_tampering_missing_and_extra_files(self):
        relative = self.exported()
        original = (self.out / relative).read_bytes()
        (self.out / relative).write_bytes(original + b" ")
        with self.assertRaisesRegex(raw.RawValidationError, "哈希"):
            corpus.audit(self.db, self.out)
        (self.out / relative).write_bytes(original)
        extra = self.out / "extra.json"
        extra.write_bytes(b"{}")
        with self.assertRaisesRegex(raw.RawValidationError, "文件集合"):
            corpus.audit(self.db, self.out)
        extra.unlink()
        (self.out / relative).unlink()
        with self.assertRaisesRegex(raw.RawValidationError, "文件集合"):
            corpus.audit(self.db, self.out)

    def test_audit_rechecks_evidence_after_attacker_updates_manifest_hash(self):
        relative = self.exported()
        original = self.read(relative)
        for change in (lambda d: d["segments"][0].update(text="截断"),
                       lambda d: d["segments"][0].update(speaker="错误"),
                       lambda d: d["segments"][0].update(raw_text="篡改原文"),
                       lambda d: d["segments"][0].update(line_start=2),
                       lambda d: d["segments"][0]["source"].update(byte_start=3),
                       lambda d: d["segments"].pop(),
                       lambda d: d.update(warnings=[]),
                       lambda d: d["segments"][5].update(review_status="reviewed")):
            value = deepcopy(original)
            change(value)
            self.rewrite(relative, value, rehash=True)
            with self.subTest(change=change), self.assertRaises(raw.RawValidationError):
                corpus.audit(self.db, self.out)
        self.rewrite(relative, original, rehash=True)
        self.assertEqual(corpus.audit(self.db, self.out)["status"], "ok")

    def test_audit_catches_index_duplicate_and_reports_omission_after_rehash(self):
        self.exported()
        for name, jsonl in (("index.jsonl", True), ("files.jsonl", True),
                            ("issues.jsonl", True), ("controls.jsonl", True)):
            original = self.jsonl(name)
            value = original + [original[0]] if name == "index.jsonl" else original[1:]
            self.rewrite(name, value, jsonl=jsonl, rehash=True)
            with self.subTest(name=name), self.assertRaises(raw.RawValidationError):
                corpus.audit(self.db, self.out)
            self.rewrite(name, original, jsonl=jsonl, rehash=True)
        summary = self.read("summary.json")
        summary["stats"]["unknown_lines"] = 0
        self.rewrite("summary.json", summary, rehash=True)
        with self.assertRaisesRegex(raw.RawValidationError, "summary"):
            corpus.audit(self.db, self.out)

    def test_audit_rejects_forged_full_selection_and_missing_database_source(self):
        self.ingest(paths=[A])
        corpus.export_corpus(self.db, self.out, paths=[A])
        manifest = self.read("manifest.json")
        manifest["selection"] = "full"
        self.rewrite("manifest.json", manifest)
        with self.assertRaisesRegex(raw.RawValidationError, "缺少剧情"):
            corpus.audit(self.db, self.out)

    def test_audit_detects_database_index_damage_after_export(self):
        self.exported()
        self.mutate_db("DELETE FROM source_line WHERE line_number=1 AND file_id IN "
                       "(SELECT file_id FROM source_file WHERE path=?)", (A,))
        with self.assertRaisesRegex(raw.RawValidationError, "物理行索引"):
            corpus.audit(self.db, self.out)

    def test_cli_scan_export_audit_and_failure(self):
        self.ingest()
        def cli(*args):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = corpus.main(list(args))
            return code, stdout.getvalue(), stderr.getvalue()
        code, out, err = cli("scan", "--db", str(self.db), "--output", str(self.root / "scan"),
                             "--path", A, "--path", EMPTY)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["files"], 2)
        self.assertEqual(cli("export", "--db", str(self.db), "--output", str(self.out))[0], 0)
        code, out, err = cli("audit", "--db", str(self.db), "--output", str(self.out))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["status"], "ok")
        code, out, err = cli("export", "--db", str(self.db), "--output", str(self.out))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error", json.loads(err))


if __name__ == "__main__":
    unittest.main()
