"""Real field samples use temporary indexes and unchanged, optional local sources."""

import json
from pathlib import Path
import tempfile
import unittest

from lot.structured import TABLES, ingest, query


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/source/ArknightsGameData"
METADATA = ROOT / "data/source/fetch_meta.json"
SAMPLES = {
    TABLES[0]: [
        "/handbookDict/char_500_noirc/storyTextAudio/0/stories/0",
        "/handbookDict/char_002_amiya/storyTextAudio/0",
        "/handbookDict/char_002_amiya/storyTextAudio/5",
        "/handbookDict/char_002_amiya/storyTextAudio/4/stories/0",
        "/handbookDict/char_003_kalts/storyTextAudio/8/stories/0",
        "/handbookStageData/char_009_12fce/description",
        "/npcDict/npc_2005_wywu/name",
        "/handbookDict/char_002_amiya/handbookAvgList",
    ],
    TABLES[1]: [
        "/charWords/char_102_texas_CN_005", "/charWords/char_102_texas_CN_001/voiceText",
        "/charWords/char_1001_amiya2_CN_001", "/charExtraWords/char_1052_kalts2_EX_CN_303/voiceText",
        "/voiceLangTypeDict/CN_MANDARIN/name", "/fesVoiceWeight/NEW_YEAR/weight",
        "/fesVoiceData/BIRTHDAY/timeData/0/interval/endTs",
    ],
    TABLES[2]: [
        "/char_102_texas/infoTextAudio/0/infoList/0/infoText",
        "/char_102_texas/storyTextAudio/0/stories/0/storyText", "/char_102_texas/storyTextAudio/15",
    ],
}


@unittest.skipUnless(METADATA.is_file() and all((SOURCE / path).is_file() for path in TABLES), "固定源与 metadata 未恢复")
class StructuredSampleTests(unittest.TestCase):
    def test_real_fields_preserve_variants_conditions_and_distinct_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = Path(temporary) / "sample.sqlite3"
            found = {}
            for path, pointers in SAMPLES.items():
                result = ingest(SOURCE, METADATA, db, paths=[path], pointers=pointers)
                self.assertFalse(result["files"][0]["complete"])
                self.assertEqual(result["added_fields"], len(pointers))
                file_id = result["files"][0]["file_id"]
                raw = (SOURCE / path).read_bytes()
                document = json.loads(raw)
                for pointer in pointers:
                    response = query(db, file_id, pointer)
                    expected = document
                    for token in pointer[1:].split("/"):
                        token = token.replace("~1", "/").replace("~0", "~")
                        expected = expected[int(token)] if isinstance(expected, list) else expected[token]
                    self.assertEqual(response["value"], expected)
                    self.assertEqual(response["raw_text"].encode(), raw[response["byte_start"]:response["byte_end"]])
                    self.assertGreaterEqual(response["line_start"], 1)
                    self.assertIn(response["raw_text"], response["context"]["text"])
                    found[path, pointer] = response
                repeated = ingest(SOURCE, METADATA, db, paths=[path], pointers=pointers)
                self.assertEqual(repeated["added_fields"], 0)
                self.assertEqual(repeated["files"][0]["file_id"], file_id)
            h, c, o = TABLES
            first = found[h, SAMPLES[h][1]]["value"]
            later = found[h, SAMPLES[h][2]]["value"]
            self.assertEqual(first["storyTitle"], later["storyTitle"])
            self.assertIn("142cm", first["stories"][0]["storyText"])
            self.assertIn("150cm", later["stories"][0]["storyText"])
            self.assertNotEqual(first["stories"][0]["patchIdList"], later["stories"][0]["patchIdList"])
            patch = found[h, SAMPLES[h][3]]["value"]
            self.assertEqual((patch["unLockType"], patch["unLockParam"], patch["unLockString"]), ("PATCH", "char_1001_amiya2", "？？？？？"))
            display = found[h, SAMPLES[h][4]]["value"]
            self.assertEqual((display["unLockType"], display["showType"], display["showParam"]), ("DIRECT", "STAGE", "st_15-03"))
            self.assertEqual(found[h, SAMPLES[h][7]]["value"], [])
            awakening = found[c, SAMPLES[c][0]]["value"]
            self.assertEqual(awakening["unlockParam"], [{"valueStr": None, "valueInt": 1}] * 2)
            self.assertIsNone(awakening["lockDescription"])
            variant = found[c, SAMPLES[c][2]]["value"]
            self.assertEqual((variant["wordKey"], variant["charId"]), ("char_1001_amiya2", "char_002_amiya"))
            self.assertIn("\n", found[c, SAMPLES[c][3]]["value"])
            self.assertEqual(found[c, SAMPLES[c][5]]["raw_text"], "50.0")
            self.assertEqual(found[c, SAMPLES[c][6]]["value"], -1)
            old, new = found[o, SAMPLES[o][0]], found[c, SAMPLES[c][1]]
            self.assertEqual(old["value"], "接下来我的工作是保证你的安全。")
            self.assertEqual(new["value"], "我接下来的任务是保护博士你的安全。")
            self.assertNotEqual(old["file_id"], new["file_id"])
            self.assertIsNone(found[o, SAMPLES[o][1]]["value"])
            self.assertFalse(found[o, SAMPLES[o][2]]["value"]["unLockorNot"])
