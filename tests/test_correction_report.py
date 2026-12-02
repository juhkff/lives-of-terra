"""End-to-end human decisions against a small real SQLite evidence fixture."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_compact_samples as fixtures
from lot import compact_samples as samples
from lot import correction_report as reports
from lot import corrections


class CorrectionReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CompactSampleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        self.root = self.fixture.root
        self.ledger = self.root / "corrections.sqlite3"
        self.baseline = samples.build(self.db)
        self.descriptors = reports.describe_targets(self.baseline)
        self.story_target = next(d["target"] for d in self.descriptors if d["label"].endswith("L3"))
        self.field_target = next(d["target"] for d in self.descriptors if d["target"]["source"].get("pointer") == "/stories/0/storyText")

    def record(self, key, target=None, changes=None, supersedes=(), action="replace"):
        return {"record_id": key, "target": deepcopy(target or self.story_target), "action": action,
                "changes": changes if changes is not None else {"text": "人工展示<script>：身份尚未确定", "note": "仅修订展示", "review": "needs_review"},
                "supersedes": list(supersedes), "author": "fixture reviewer", "reason": "回查原文的小样本测试",
                "created_at": "2026-12-02T18:00:00+08:00"}

    def put(self, *records):
        return corrections.import_bundle(self.ledger, {"schema_version": 1, "records": list(records)})

    def test_edit_export_rebuild_subprocess_and_retract_preserve_raw(self):
        raw_before = self.db.read_bytes()
        first = reports.export_report(self.db, self.ledger, self.root / "before")
        self.put(self.record("edit"))
        self.put(self.record("field-note", self.field_target, {"note": "PATCH 条件不解释为剧情时间", "review": "needs_review"}))
        corrected = reports.build(self.db, self.ledger)
        self.assertEqual(corrected, reports.build(self.db, self.ledger))
        segment = corrected["stories"][0]["segments"][-1]
        self.assertEqual(segment["raw_text"].encode(), self.fixture.story.splitlines(keepends=True)[-1])
        self.assertEqual(samples.reading_text(segment), "人工展示<script>：身份尚未确定")
        self.assertEqual(segment["human_correction"]["status"], "applied")
        self.assertEqual(corrected["fields"][0]["value"], self.fixture.value)
        self.assertEqual(corrected["fields"][0]["text_blocks"][0]["value"], self.fixture.value["stories"][0]["storyText"])
        self.assertIn("人工展示&lt;script&gt;", samples.render_html(corrected))
        self.assertNotIn("人工展示<script>", samples.render_html(corrected))
        self.assertIn("PATCH 条件不解释", samples.render_markdown(corrected))
        # A new Python process must load and apply the persisted decision, with no browser state.
        program = '''import json,sys
from lot import compact_samples as s
from lot.correction_report import build
s.STORIES=(("剧情","story.txt"),)
s.FIELDS=(("字段","field.json",""),)
r=build(sys.argv[1],sys.argv[2])
print(json.dumps(r["stories"][0]["segments"][-1]["display_override"],ensure_ascii=False))
'''
        result = subprocess.run([sys.executable, "-c", program, str(self.db), str(self.ledger)], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), "人工展示<script>：身份尚未确定")
        after = reports.export_report(self.db, self.ledger, self.root / "after")
        exported = json.loads((self.root / "after" / "corrections.json").read_text())
        clone = self.root / "clone.sqlite3"
        corrections.import_bundle(clone, exported)
        self.assertEqual(reports.build(self.db, clone), corrected)
        self.assertNotEqual(first["report_id"], after["report_id"])
        old = next(r for r in corrections.report_status(self.ledger)["reports"] if r["report_id"] == first["report_id"])
        self.assertEqual(old["status"], "stale")
        self.put(self.record("undo", changes={}, supersedes=["edit"], action="retract"))
        restored = reports.build(self.db, self.ledger)
        item = restored["stories"][0]["segments"][-1]
        self.assertEqual(samples.reading_text(item), samples.reading_text(self.baseline["stories"][0]["segments"][-1]))
        self.assertEqual(item["human_correction"]["status"], "withdrawn")
        self.assertEqual(len(item["human_correction"]["history"]), 2)
        self.assertEqual(self.db.read_bytes(), raw_before)
        self.assertTrue((self.root / "before" / "comparison.html").exists())
        with self.assertRaises(FileExistsError):
            reports.export_report(self.db, self.ledger, self.root / "before")

    def test_conflicts_and_changed_processor_never_override_automatic(self):
        self.put(self.record("a"), self.record("b", changes={"text": "另一修订"}))
        conflicted = reports.build(self.db, self.ledger)
        item = conflicted["stories"][0]["segments"][-1]
        self.assertEqual(item["human_correction"]["status"], "conflict")
        self.assertNotIn("display_override", item)
        self.put(self.record("resolved", supersedes=["a", "b"]))
        self.assertIn("display_override", reports.build(self.db, self.ledger)["stories"][0]["segments"][-1])
        changed = deepcopy(self.baseline)
        changed["code_sha256"] = "0" * 64
        with patch.object(samples, "build", return_value=changed):
            stale = reports.build(self.db, self.ledger)
        item = stale["stories"][0]["segments"][-1]
        self.assertEqual(item["human_correction"]["status"], "needs_review")
        self.assertNotIn("display_override", item)

    def test_conditions_are_annotation_only_and_logical_anchors_detect_source_changes(self):
        condition = next(d["target"] for d in self.descriptors if d["target"]["source"].get("pointer") == "/stories/0/showParam")
        with self.assertRaises(ValueError):
            self.put(self.record("bad", condition, {"text": "不允许改写源条件"}))
        self.put(self.record("note", condition, {"note": "待核显示条件", "review": "needs_review"}))
        report = reports.build(self.db, self.ledger)
        item = next(c for c in report["fields"][0]["conditions"] if c["key"] == "showParam")
        self.assertEqual(item["value"], "st_15-03")
        self.assertEqual(item["human_correction"]["status"], "applied")
        target = deepcopy(condition)
        target["source"]["sha256"] = "b" * 64
        state = corrections.resolve(self.ledger, [target])
        self.assertEqual(state["by_target"][target["target_id"]]["status"], "needs_review")

    def test_sample_dependency_isolation_and_registration_race(self):
        targets = [d["target"] for d in self.descriptors]
        story = [t for t in targets if t["scope_id"] == self.story_target["scope_id"]]
        fields = [t for t in targets if t["scope_id"] == self.field_target["scope_id"]]
        before = corrections.resolve(self.ledger, targets)
        corrections.register_report(self.ledger, "story-before", story)
        corrections.register_report(self.ledger, "fields-before", fields)
        self.put(self.record("edit"))
        statuses = {r["report_id"]: r["status"] for r in corrections.report_status(self.ledger)["reports"]}
        self.assertEqual(statuses, {"story-before": "stale", "fields-before": "current"})
        with self.assertRaises(ValueError):
            corrections.register_report(self.ledger, "raced", targets, expected_scope_states=before["scope_states"])
        self.assertNotIn("raced", {r["report_id"] for r in corrections.report_status(self.ledger)["reports"]})

    def test_failed_export_never_registers_nonexistent_or_partial_report(self):
        blocker = self.root / "ordinary-file"
        blocker.write_text("this is not a directory")
        with self.assertRaises(OSError):
            reports.export_report(self.db, self.ledger, blocker / "output")
        self.assertFalse(self.ledger.exists())
        self.assertEqual(corrections.report_status(self.ledger)["reports"], [])
        with patch.object(reports, "render_editor", side_effect=ValueError("render failed")):
            with self.assertRaises(ValueError):
                reports.export_report(self.db, self.ledger, self.root / "failed-render")
        self.assertFalse((self.root / "failed-render").exists())
        self.assertFalse(self.ledger.exists())
        with patch.object(corrections, "register_reports", side_effect=ValueError("snapshot changed")):
            with self.assertRaises(ValueError):
                reports.export_report(self.db, self.ledger, self.root / "unregistered")
        self.assertEqual(len(list((self.root / "unregistered").iterdir())), 6)
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main()
