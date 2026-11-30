"""Optional integration checks against three stories in the pinned checkout.

Unit fixtures remain network-free. This check skips when local source artifacts
are absent, and never downloads data or writes to the project data directory.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lot.raw import ingest, query_lines


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/source/ArknightsGameData"
METADATA = ROOT / "data/source/fetch_meta.json"
SAMPLES = {
    "zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt":
        (147, {9: "杜宾", 30: "阿米娅"}),
    "zh_CN/gamedata/story/activities/a001/level_a001_01_beg.txt":
        (272, {6: "？？？", 44: "可萝尔"}),
    "zh_CN/gamedata/story/obt/memory/story_12fce_1_1.txt":
        (294, {6: None, 7: None, 8: None, 9: "？？？"}),
}
VARIANTS = {
    "zh_CN/gamedata/story/activities/act10d5/level_act10d5_st04.txt": {578: "凛冬"},
    "zh_CN/gamedata/story/activities/act15mini/level_act15mini_st01.txt":
        {1126: "麦哲伦", 1128: "寒檀"},
    "zh_CN/gamedata/story/activities/act33side/level/act33side_09_b.txt":
        {5: "特蕾西娅", 6: "特蕾西娅"},
}


@unittest.skipUnless(METADATA.is_file() and all((SOURCE / path).is_file() for path in SAMPLES),
                     "fixed local source/metadata absent; no automatic download")
class RawSamplesTests(unittest.TestCase):
    @unittest.skipUnless(all((SOURCE / path).is_file() for path in VARIANTS),
                         "name-variant source samples absent")
    def test_observed_name_variants_preserve_original_labels_and_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "raw.sqlite3"
            result = ingest(SOURCE, METADATA, db, paths=list(VARIANTS))
            with closing(sqlite3.connect(db)) as connection:
                for item in result["files"]:
                    response = query_lines(db, item["file_id"], 1, max(item["lines"], 1))
                    self.assertEqual(response["text"].encode("utf-8"),
                                     (SOURCE / item["path"]).read_bytes())
                    names = dict(connection.execute(
                        "SELECT line_number, raw_name FROM display_name_occurrence WHERE file_id = ?",
                        (item["file_id"],),
                    ))
                    for number, expected in VARIANTS[item["path"]].items():
                        self.assertEqual(names.get(number), expected)

    def test_three_story_types_roundtrip_and_literal_name_positions(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "raw.sqlite3"
            result = ingest(SOURCE, METADATA, db, paths=list(SAMPLES))
            self.assertEqual(result["inserted"], 3)
            with closing(sqlite3.connect(db)) as connection:
                for item in result["files"]:
                    expected_count, name_checks = SAMPLES[item["path"]]
                    original = (SOURCE / item["path"]).read_bytes()
                    response = query_lines(db, item["file_id"], 1, expected_count)
                    self.assertEqual(response["line_count"], expected_count)
                    self.assertEqual(len(response["lines"]), expected_count)
                    self.assertEqual(response["text"].encode("utf-8"), original)
                    self.assertEqual([line["line_number"] for line in response["lines"]],
                                     list(range(1, expected_count + 1)))
                    cursor = 0
                    for line in response["lines"]:
                        self.assertEqual(line["byte_start"], cursor)
                        self.assertEqual(line["text"].encode("utf-8"),
                                         original[cursor:line["byte_end"]])
                        cursor = line["byte_end"]
                    self.assertEqual(cursor, len(original))
                    names = dict(connection.execute(
                        "SELECT line_number, raw_name FROM display_name_occurrence WHERE file_id = ?",
                        (item["file_id"],),
                    ))
                    for number, name in name_checks.items():
                        self.assertEqual(names.get(number), name)
            repeated = ingest(SOURCE, METADATA, db, paths=list(SAMPLES))
            self.assertEqual((repeated["inserted"], repeated["existing"]), (0, 3))
            self.assertEqual([item["file_id"] for item in repeated["files"]],
                             [item["file_id"] for item in result["files"]])


if __name__ == "__main__":
    unittest.main()
