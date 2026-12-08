"""Independent real-source expectations selected before running the converter.

Mechanical assertions do not prove branch execution, identity or semantic truth.
The fixture's must_not_infer entries also define the human review boundaries.
"""
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest

from lot import compact, structured

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/records/raw.sqlite3"
GOLD = ROOT / "tests/fixtures/compact_corpus_gold.json"


@unittest.skipUnless(DB.exists(), "需要本地固定版本原文库；测试不会下载语料")
class CompactCorpusGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gold = json.loads(GOLD.read_text(encoding="utf-8"))
        cls.converter_sha256 = hashlib.sha256(Path(compact.__file__).read_bytes()).hexdigest()
        cls.connection = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
        cls.addClassCleanup(cls.connection.close)
        cls.payloads = {}

    def source_bytes(self, source):
        key = source["file_id"]
        if key not in self.payloads:
            row = self.connection.execute("""
                SELECT f.path, f.sha256, f.raw_bytes, s.source_commit
                FROM source_file f JOIN snapshot s USING(snapshot_id) WHERE file_id=?
            """, (key,)).fetchone()
            self.assertIsNotNone(row)
            self.payloads[key] = row
        path, digest, raw, commit = self.payloads[key]
        self.assertEqual(path, source["path"])
        self.assertEqual(digest, source["sha256"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertEqual(commit, self.gold["commit"])
        return raw

    def test_thirteen_story_cases_preserve_literal_text_branches_and_unknowns(self):
        cases = [case for case in self.gold["cases"] if case["source_type"] != "indexed_json"]
        self.assertEqual(len(cases), 13)
        for case in cases:
            with self.subTest(case=case["id"], title=case["title"]):
                source = case["source"]
                raw = self.source_bytes(source)
                excerpt = raw[source["byte_start"]:source["byte_end"]]
                self.assertEqual(hashlib.sha256(excerpt).hexdigest(), source["excerpt_sha256"])
                result = compact.convert_story(raw)
                self.assertEqual(b"".join(s["raw_text"].encode("utf-8") for s in result["segments"]), raw)
                segments = {s["line_start"]: s for s in result["segments"]}
                for assertion in case["assertions"]:
                    with self.subTest(assertion=assertion):
                        if assertion["type"] == "source_roundtrip":
                            subset = [segments[number] for number in range(assertion["line_start"], assertion["line_end"] + 1)]
                            self.assertEqual(b"".join(s["raw_text"].encode("utf-8") for s in subset), excerpt)
                            self.assertEqual(subset[0]["byte_start"], source["byte_start"])
                            self.assertEqual(subset[-1]["byte_end"], source["byte_end"])
                        elif assertion["type"] == "segment_equals":
                            segment = segments[assertion["line"]]
                            historical = assertion.get("historical_expected_by_code_sha256", {})
                            expected = historical.get(self.converter_sha256, assertion["expected"])
                            for key, value in expected.items():
                                actual = (hashlib.sha256(segment["text"].encode("utf-8")).hexdigest()
                                          if key == "text_sha256" else segment[key])
                                self.assertEqual(actual, value, (assertion["line"], key))
                        else:
                            self.fail("未实现的人工金标断言：" + assertion["type"])
                self.assertTrue(case["must_not_infer"])

    def test_four_structured_cases_keep_conditions_and_each_tables_own_wording(self):
        cases = [case for case in self.gold["cases"] if case["source_type"] == "indexed_json"]
        self.assertEqual(len(cases), 4)
        documents = {}
        for case in cases:
            with self.subTest(case=case["id"], title=case["title"]):
                for source in case["sources"]:
                    raw = self.source_bytes(source)
                    field = structured.query(DB, source["file_id"], source["pointer"], context_lines=0)
                    for key, expected in source.items():
                        self.assertEqual(field[key], expected, key)
                    self.assertEqual(field["raw_text"].encode("utf-8"), raw[source["byte_start"]:source["byte_end"]])
                for assertion in case["assertions"]:
                    raw = self.source_bytes(assertion)
                    field = structured.query(DB, assertion["file_id"], assertion["json_pointer"], context_lines=0)
                    if assertion["type"] == "json_value_equals":
                        self.assertEqual(field["value"], assertion["expected"])
                    elif assertion["type"] == "json_text_contains":
                        self.assertIsInstance(field["value"], str)
                        self.assertIn(assertion["expected_substring"], field["value"])
                    else:
                        self.fail("未实现的人工金标断言：" + assertion["type"])
                    self.assertEqual(json.loads(field["raw_text"]), field["value"])
                    if assertion["file_id"] not in documents:
                        documents[assertion["file_id"]] = json.loads(raw)
                    value = documents[assertion["file_id"]]
                    for token in assertion["json_pointer"].split("/")[1:]:
                        key = token.replace("~1", "/").replace("~0", "~")
                        value = value[int(key)] if isinstance(value, list) else value[key]
                    self.assertEqual(value, field["value"])
                self.assertTrue(case["must_not_infer"])


if __name__ == "__main__":
    unittest.main()
