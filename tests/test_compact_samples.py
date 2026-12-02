"""Readonly assembly, address retention and safe standalone report exports."""

from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lot import compact_samples as samples
from lot.json_fields import parse_fields
from lot.raw import RawValidationError, _identity, _line_spans, _open_database
from lot.structured import PARSER_VERSION, _extension


class CompactSampleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.db = self.root / "raw.sqlite3"
        self.story = ('[Decision(options="A;B", values="1;2")]\r\n'
                      '[Predicate(references="1")]\r\n'
                      '[name="？？？"]<script>alert(1)</script>{@nickname}\r\n').encode()
        self.value = {"storyTitle": "原始标题<title>", "voiceId": "CN_001", "voiceType": "ONLY_TEXT",
                      "stories": [{"storyText": "同标题下的内容<script>", "patchIdList": ["patch-a"],
                                   "unLockParam": None, "showType": "STAGE", "showParam": "st_15-03",
                                   "unLockLevel": 20, "unLockLevelAdditive": 5}]}
        with closing(_open_database(self.db)) as connection:
            _extension(connection)
            with connection:
                connection.execute("INSERT INTO snapshot VALUES (?,?,?,?,?,?,?)", (
                    "snapshot", "https://example.test/source", samples.COMMIT, "2026-11-16T16:02:03+08:00",
                    "test-version", "a" * 64, "{}"))
                self.add_file(connection, "story", "story.txt", self.story)
                raw = json.dumps(self.value, ensure_ascii=False, indent=2).encode()
                self.add_file(connection, "json", "zh_CN/gamedata/excel/field.json", raw)
                fields = parse_fields(raw)
                connection.execute("INSERT INTO json_document VALUES (?,?,?)", ("json", PARSER_VERSION, len(fields)))
                connection.executemany("INSERT INTO json_field VALUES (?,?,?,?,?,?,?)", [
                    (_identity("field", "json", PARSER_VERSION, f.pointer), "json", PARSER_VERSION,
                     f.pointer, f.json_type, f.byte_start, f.byte_end) for f in fields])
        self.patches = [patch.object(samples, "STORIES", (("剧情", "story.txt"),)),
                        patch.object(samples, "FIELDS", (("字段", "field.json", ""),))]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def add_file(connection, file_id, path, raw):
        spans = _line_spans(raw)
        connection.execute("INSERT INTO source_file VALUES (?,?,?,?,?,?,?)", (
            file_id, "snapshot", path, hashlib.sha256(raw).hexdigest(), len(raw), raw, len(spans)))
        connection.executemany("INSERT INTO source_line VALUES (?,?,?,?)", [
            (file_id, number, start, end) for number, start, end in spans])

    def test_readonly_deterministic_address_and_condition_preservation(self):
        before = self.db.read_bytes()
        first = samples.build(self.db)
        self.assertEqual(first, samples.build(self.db))
        self.assertEqual(self.db.read_bytes(), before)
        story, field = first["stories"][0], first["fields"][0]
        self.assertEqual("".join(s["raw_text"] for s in story["segments"]).encode(), self.story)
        self.assertTrue(all(s["source"]["file_id"] == "story" for s in story["segments"]))
        self.assertEqual(story["stats"]["reading_chars"], sum(len(samples.reading_text(s)) for s in story["segments"]))
        self.assertGreater(story["stats"]["reading_chars"], story["stats"]["body_chars"])
        self.assertEqual(field["value"], self.value)
        self.assertEqual(field["text_blocks"][0]["value"], self.value["stories"][0]["storyText"])
        conditions = {c["key"]: c for c in field["conditions"]}
        self.assertIsNone(conditions["unLockParam"]["value"])
        self.assertEqual(conditions["patchIdList"]["value"], ["patch-a"])
        self.assertEqual(conditions["unLockLevel"]["value"], 20)
        self.assertEqual(conditions["unLockLevelAdditive"]["value"], 5)
        self.assertEqual(conditions["showParam"]["source"]["pointer"], "/stories/0/showParam")
        self.assertTrue(all("field_id" in c["source"] for c in field["conditions"]))
        metadata = {item["key"]: item for item in field["metadata"]}
        self.assertEqual(metadata["storyTitle"]["value"], "原始标题<title>")
        self.assertEqual(metadata["voiceId"]["source"]["pointer"], "/voiceId")
        self.assertEqual(metadata["voiceType"]["value"], "ONLY_TEXT")
        self.assertNotIn("voiceType", conditions)

    def test_standalone_html_escapes_raw_and_rendered_content(self):
        report = samples.build(self.db)
        page = samples.render_html(report)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("references", page)
        self.assertIn("未解释", page)
        self.assertIn("st_15-03", page)
        self.assertIn("原始标题&lt;title&gt;", page)
        self.assertIn("{@nickname}", page)
        self.assertIn("？？？：&lt;script&gt;", page)
        self.assertIn("？？？：<script>", samples.render_markdown(report))
        self.assertNotIn("<script src=", page)

    def test_export_deterministic_and_refuses_overwrite(self):
        report = samples.build(self.db)
        one, two = self.root / "one", self.root / "two"
        samples.export(report, one)
        samples.export(report, two)
        for name in ("samples.json", "reading.md", "comparison.html"):
            self.assertEqual((one / name).read_bytes(), (two / name).read_bytes())
        self.assertEqual(json.loads((one / "samples.json").read_text()), report)
        self.assertIn("同标题下的内容<script>", (one / "reading.md").read_text())
        with self.assertRaises(FileExistsError):
            samples.export(report, one)

    def test_markdown_preserves_nonphysical_unicode_separators(self):
        report = samples.build(self.db)
        literal = "甲\u2028乙\v丙\f丁\u0085戊"
        report["stories"][0]["segments"][0]["text"] = literal
        report["fields"][0]["text_blocks"][0]["value"] = literal
        self.assertEqual(samples.render_markdown(report).count(literal), 2)
        self.assertEqual(samples.render_html(report).count(literal), 2)

    def test_missing_source_fails_without_creating_database(self):
        missing = self.root / "absent.sqlite3"
        self.assertEqual(samples.main(["--db", str(missing), "--output", str(self.root / "out")]), 1)
        self.assertFalse(missing.exists())
        self.assertFalse((self.root / "out").exists())
        with patch.object(samples, "STORIES", (("缺失", "absent.txt"),)):
            with self.assertRaises(RawValidationError):
                samples.build(self.db)

    def test_rejects_false_source_line_address_even_when_bytes_reconstruct(self):
        converted = deepcopy(samples.convert_story(self.story))
        converted["segments"][-1]["line_end"] = 99
        with patch.object(samples, "convert_story", return_value=converted):
            with self.assertRaisesRegex(RawValidationError, "来源覆盖错误"):
                samples.build(self.db)
