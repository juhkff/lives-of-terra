"""Evidence-backed safety cases when expanding or replacing reading targets."""
from copy import deepcopy
import unittest

import test_correction_report as fixtures
from lot import corrections
from lot.corpus_corrections import review


class CorpusCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CorrectionReportTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ledger = self.fixture.ledger
        self.targets = [deepcopy(d["target"]) for d in self.fixture.descriptors]
        self.original = self.fixture.story_target
        self.scope = self.original["scope_id"]
        self.scopes = sorted({t["scope_id"] for t in self.targets})
        self.fixture.put(self.fixture.record("old-reading"))

    def test_unchanged_applies_but_changed_source_rule_or_value_requires_review(self):
        good = review(self.ledger, self.targets, assessed_scopes=self.scopes)
        self.assertEqual(good["heads"][0]["status"], "applied")
        self.assertIn("text", good["heads"][0]["changes"])
        for part, key in (("source", "sha256"), ("basis", "code_sha256"),
                          ("basis", "value_sha256")):
            changed = deepcopy(self.targets)
            current = next(t for t in changed if t["target_id"] == self.original["target_id"])
            current[part][key] = "e" * 64
            state = review(self.ledger, changed, assessed_scopes=self.scopes)
            self.assertEqual(state["heads"][0]["status"], "needs_review", (part, key))
            self.assertEqual(state["heads"][0]["changes"], {})

    def test_split_and_merge_never_inherit_old_overlay(self):
        remaining = [t for t in self.targets if t["target_id"] != self.original["target_id"]]
        for replacement_ids in (("split-left", "split-right"), ("merged-paragraph",)):
            changed = deepcopy(remaining)
            for replacement in replacement_ids:
                target = deepcopy(self.original)
                target["target_id"] = replacement
                changed.append(target)
            state = review(self.ledger, changed, assessed_scopes=self.scopes)
            self.assertEqual(state["heads"][0]["status"], "target_removed_needs_review")
            self.assertEqual(state["heads"][0]["changes"], {})
            resolved = corrections.resolve(self.ledger, changed)
            for replacement in replacement_ids:
                self.assertEqual(resolved["by_target"][replacement]["status"], "automatic")
            self.assertEqual(len(resolved["orphans"]), 1)

    def test_removed_whole_scope_is_detected_only_with_explicit_complete_assessment(self):
        corrections.register_report(self.ledger, "old-report", self.targets)
        before = self.ledger.read_bytes()
        other_scope = [t for t in self.targets if t["scope_id"] != self.scope]
        complete = review(self.ledger, other_scope, assessed_scopes=self.scopes)
        self.assertEqual(complete["heads"][0]["status"], "scope_removed_needs_review")
        partial_scopes = sorted({t["scope_id"] for t in other_scope})
        partial = review(self.ledger, other_scope, assessed_scopes=partial_scopes)
        self.assertEqual(partial["heads"][0]["status"], "outside_assessment")
        self.assertEqual(complete["heads"][0]["changes"], {})
        self.assertEqual(partial["heads"][0]["changes"], {})
        self.assertEqual(self.ledger.read_bytes(), before)
        # This review adds evidence; it does not silently rewrite report registration.
        self.assertEqual(corrections.report_status(self.ledger)["reports"][0]["report_id"], "old-report")

    def test_retraction_is_not_reactivated_and_bad_scope_claims_fail(self):
        self.fixture.put(self.fixture.record("withdraw", changes={},
                                             supersedes=["old-reading"], action="retract"))
        state = review(self.ledger, self.targets, assessed_scopes=self.scopes)
        self.assertEqual(len(state["heads"]), 1)
        self.assertEqual(state["heads"][0]["status"], "withdrawn")
        self.assertEqual(state["heads"][0]["changes"], {})
        with self.assertRaises(ValueError):
            review(self.ledger, self.targets, assessed_scopes=[])
        with self.assertRaises(ValueError):
            review(self.ledger, self.targets, assessed_scopes=self.scopes * 2)


if __name__ == "__main__":
    unittest.main()
