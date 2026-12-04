"""Frozen, independently selected real-source playback cases.

The fixture records literal expectations, not converter-generated snapshots.
Evidence checks walk physical bytes independently of lot.raw/compact parsers.
Mechanical checks do not establish speaker identity or branch execution.
"""

import hashlib
import json
from pathlib import Path
import sqlite3
import unittest

from lot import compact


ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/records/raw.sqlite3"
GOLD = ROOT / "tests/fixtures/playback_gold.json"


def physical_lines(raw):
    """Walk CR/LF/CRLF without using the production source-line indexer."""
    lines = []
    start = 0
    while start < len(raw):
        end = start
        while end < len(raw) and raw[end] not in (10, 13):
            end += 1
        if end < len(raw):
            end += 2 if raw[end:end + 2] == b"\r\n" else 1
        lines.append((start, end, raw[start:end].decode("utf-8")))
        start = end
    return lines


class PlaybackGoldFixtureTests(unittest.TestCase):
    def test_fixture_identifies_frozen_candidates_and_review_boundaries(self):
        gold = json.loads(GOLD.read_text(encoding="utf-8"))
        self.assertEqual(gold["commit"], "7e560050b03c34661db1d322d008733072352b2a")
        self.assertEqual(set(gold["candidate_sha256"]), {"subtitle", "charslot"})
        for digest in gold["candidate_sha256"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(sum(c["command"] == "subtitle" for c in gold["cases"]), 10)
        self.assertEqual(sum(c["command"] == "charslot" for c in gold["cases"]), 12)
        self.assertTrue(gold["must_not_infer"])
        seen = set()
        for case in gold["cases"]:
            with self.subTest(case=case["id"]):
                self.assertNotIn(case["id"], seen)
                seen.add(case["id"])
                source = case["source"]
                self.assertEqual(case["path"], source["path"])
                self.assertEqual(
                    len(source["raw_text"].encode("utf-8")),
                    source["byte_end"] - source["byte_start"],
                )
                self.assertTrue(case["must_not_infer"])
                self.assertTrue(case["assertions"])
                numbers = [a["line"] for a in case["assertions"]]
                self.assertEqual(numbers, sorted(set(numbers)))
                for assertion in case["assertions"]:
                    self.assertGreaterEqual(assertion["line"], source["line_start"])
                    self.assertLessEqual(assertion["line"], source["line_end"])
                    self.assertIn(assertion["expected"]["kind"], {
                        "cue", "text", "unknown", "choice", "condition", "dialogue",
                    })


@unittest.skipUnless(DB.exists(), "需要本地固定版本原文库；仅缺库时跳过，不下载语料")
class PlaybackGoldSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gold = json.loads(GOLD.read_text(encoding="utf-8"))
        cls.connection = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
        cls.addClassCleanup(cls.connection.close)
        cls.connection.execute("PRAGMA query_only=ON")
        cls.connection.execute("BEGIN")
        cls.sources = {}
        cls.converted = {}

    def source_bytes(self, source):
        key = source["file_id"]
        if key not in self.sources:
            row = self.connection.execute("""
                SELECT f.path, f.sha256, f.raw_bytes, s.source_commit
                FROM source_file f JOIN snapshot s USING(snapshot_id)
                WHERE f.file_id=?
            """, (key,)).fetchone()
            self.assertIsNotNone(row, "金标原文缺失，不能视为可跳过")
            self.sources[key] = row
        path, digest, raw, commit = self.sources[key]
        self.assertEqual(path, source["path"])
        self.assertEqual(digest, source["sha256"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertEqual(commit, self.gold["commit"])
        return bytes(raw)

    def test_frozen_raw_excerpts_and_independent_physical_addresses(self):
        for case in self.gold["cases"]:
            with self.subTest(case=case["id"]):
                source = case["source"]
                raw = self.source_bytes(source)
                lines = physical_lines(raw)
                chosen = lines[source["line_start"] - 1:source["line_end"]]
                self.assertEqual(len(chosen), source["line_end"] - source["line_start"] + 1)
                self.assertEqual(chosen[0][0], source["byte_start"])
                self.assertEqual(chosen[-1][1], source["byte_end"])
                self.assertEqual("".join(row[2] for row in chosen), source["raw_text"])
                self.assertEqual(
                    raw[source["byte_start"]:source["byte_end"]].decode("utf-8"),
                    source["raw_text"],
                )
                for number in range(source["line_start"], source["line_end"] + 1):
                    start, end, _ = lines[number - 1]
                    indexed = self.connection.execute("""
                        SELECT byte_start, byte_end FROM source_line
                        WHERE file_id=? AND line_number=?
                    """, (source["file_id"], number)).fetchone()
                    self.assertEqual(indexed, (start, end), number)

    def test_real_conversion_preserves_expected_text_attributes_and_unknowns(self):
        for case in self.gold["cases"]:
            source = case["source"]
            with self.subTest(case=case["id"]):
                raw = self.source_bytes(source)
                if source["file_id"] not in self.converted:
                    self.converted[source["file_id"]] = compact.convert_story(raw)
                result = self.converted[source["file_id"]]
                self.assertEqual(
                    b"".join(s["raw_text"].encode("utf-8") for s in result["segments"]), raw,
                )
                lines = physical_lines(raw)
                segments = {s["line_start"]: s for s in result["segments"]}
                for assertion in case["assertions"]:
                    with self.subTest(line=assertion["line"]):
                        number = assertion["line"]
                        segment = segments[number]
                        start, end, literal = lines[number - 1]
                        self.assertEqual(segment["line_end"], number)
                        self.assertEqual(segment["byte_start"], start)
                        self.assertEqual(segment["byte_end"], end)
                        self.assertEqual(segment["raw_text"], literal)
                        for key, expected in assertion["expected"].items():
                            self.assertEqual(segment[key], expected, key)
                        if assertion["expected"]["kind"] != "dialogue":
                            self.assertNotIn("speaker", segment)
                        warning_prefix = f"第 {number} 行："
                        warnings = [w for w in result["warnings"] if w.startswith(warning_prefix)]
                        if assertion["expected"]["kind"] == "unknown":
                            self.assertEqual(
                                segment["text"], literal.removesuffix("\n").removesuffix("\r"),
                            )
                            self.assertTrue(warnings, "unknown必须保持可见并附行号告警")
                        else:
                            self.assertFalse(warnings)
                        if assertion["expected"]["kind"] == "cue":
                            for inferred in ("清空", "关闭", "清除"):
                                self.assertNotIn(inferred, segment["text"])
                            if case["command"] == "charslot":
                                for value in assertion["expected"]["attributes"].values():
                                    self.assertIn(value, segment["text"])


if __name__ == "__main__":
    unittest.main()
