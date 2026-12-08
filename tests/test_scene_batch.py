import unittest

from lot.scene_batch import expand
from lot.scene_memory import SceneMemoryError


class SceneBatchTest(unittest.TestCase):
    def setUp(self):
        self.catalog = {"甲": "person-a"}
        self.request = {"inputs": [
            {"job_id": "target", "start": 2, "end": 4, "rows": [
                {"line": 1, "raw_name": "乙"}, {"line": 2, "raw_name": "甲"},
                {"line": 3, "raw_name": "某人"}, {"line": 4, "raw_name": "某人"},
            ]},
            {"job_id": "other"},
        ]}

    def test_compact_results_keep_explicit_anchors_and_record_omitted_speakers(self):
        response = {"speaker_labels": {"甲": "甲"},
                    "mentions": [[3, "speaker", "甲", [[0, 3], [1, 9]]]]}
        result = expand(self.request, response, self.catalog, run="test")
        self.assertEqual([(m["line"], m["person_id"]) for m in result["mentions"]],
                         [(2, "person-a"), (3, "person-a"), (4, None)])
        self.assertEqual(result["mentions"][1]["evidence"][1], {"job_id": "other", "line": 9})

    def test_rejects_bulk_attribution_of_generic_labels_and_bad_input_indexes(self):
        for response in (
            {"speaker_labels": {"某人": "甲"}, "mentions": []},
            {"speaker_labels": {}, "mentions": [[3, "speaker", "甲", [[-1, 3]]]]},
            {"speaker_labels": {}, "mentions": [[3, "speaker", "未知", [[0, 3]]]]},
        ):
            with self.subTest(response=response), self.assertRaises(SceneMemoryError):
                expand(self.request, response, self.catalog, run="test")
