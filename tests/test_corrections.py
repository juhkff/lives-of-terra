"""Correction semantics with isolated temporary ledgers; no corpus writes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import multiprocessing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import lot.corrections as corrections_module
from lot.corrections import (
    CorrectionError, CorrectionValidationError, StaleNodeError, append_record,
    export_bundle, import_bundle, main,
    register_report, register_reports, report_status, resolve,
)


def target(target_id="segment-1", scope="story-1"):
    return {
        "target_id": target_id, "scope_id": scope,
        "source": {"file_id": "fixed-file-id", "sha256": "a" * 64,
                   "line_start": 1, "line_end": 2},
        "basis": {"processor_version": "fixture-v1", "code_sha256": "b" * 64,
                  "value_sha256": "c" * 64},
        "automatic": {"text": "原始显示名：原始阅读文字", "kind": "unknown"},
        "editable": {"text": True, "kind": ["unknown", "cue", "folded"]},
    }


def record(record_id="first", *, at=None, supersedes=(), changes=None, action="replace"):
    return {
        "record_id": record_id, "target": target() if at is None else deepcopy(at),
        "action": action,
        "changes": {"text": "人工署名：人工阅读文字"} if changes is None else deepcopy(changes),
        "supersedes": list(supersedes), "author": "fixture reviewer", "reason": "核对原文",
        "created_at": "2026-12-02T09:00:00+08:00",
    }


def bundle(*records):
    return {"schema_version": 1, "records": list(records)}


def append_in_process(db, incoming, ready, start, results):
    """Use independent interpreters/connections, not a shared Python lock."""
    ready.put(incoming["record_id"])
    if not start.wait(timeout=10):
        results.put(("error", "fixture start timeout"))
        return
    try:
        result = append_record(db, incoming, expected_heads=["first"])
    except StaleNodeError:
        results.put(("stale", incoming["record_id"]))
    except Exception as exc:
        results.put(("error", repr(exc)))
    else:
        results.put(("inserted", result["record_ids"][0]))


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.db = self.root / "records" / "corrections.sqlite3"

    def load(self, *records):
        return import_bundle(self.db, bundle(*records))

    def entry(self, at=None):
        at = target() if at is None else at
        return resolve(self.db, [at])["by_target"][at["target_id"]]

    def counts(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return {name: connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                    for name in ("correction", "report", "scope_observation", "report_dependency")}

    def statuses(self):
        return {entry["report_id"]: entry for entry in report_status(self.db)["reports"]}

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_ledger_reads_do_not_create_even_parent_directory(self):
        self.assertEqual(export_bundle(self.db), bundle())
        self.assertEqual(report_status(self.db)["reports"], [])
        self.assertEqual(self.entry()["status"], "automatic")
        self.assertFalse(self.db.parent.exists())

    def test_replay_export_restart_and_read_operations_preserve_ledger_bytes(self):
        first = record(changes={"text": "<script> 中文\r\n&", "review": "unreviewed", "note": "待议"})
        self.assertEqual(self.load(first)["inserted"], 1)
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        exported = export_bundle(self.db)
        self.assertEqual(exported, bundle(first))
        self.assertEqual(self.entry()["changes"], first["changes"])
        self.assertEqual(self.entry()["status"], "applied")
        report_status(self.db)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)
        self.assertEqual(self.load(deepcopy(first))["unchanged"], 1)
        self.assertEqual(self.load(first, deepcopy(first))["inserted"], 0)
        self.assertEqual(export_bundle(self.db), exported)
        other = self.root / "roundtrip.sqlite3"
        import_bundle(other, exported)
        self.assertEqual(resolve(other, [target()]), resolve(self.db, [target()]))

    def test_replace_is_full_baseline_override_not_incremental_patch(self):
        self.load(record(changes={"text": "old text", "kind": "folded", "note": "old note"}))
        self.load(record("second", supersedes=["first"], changes={"note": "new note"}))
        entry = self.entry()
        self.assertEqual(entry["status"], "applied")
        self.assertEqual(entry["changes"], {"note": "new note"})
        self.load(record("third", supersedes=["second"], changes={}))
        self.assertEqual(self.entry()["changes"], {})
        self.assertEqual(self.entry()["heads"], ["third"])

    def test_timestamp_and_file_order_do_not_select_a_winner(self):
        early = record("z-early")
        late = record("a-late", changes={"text": "conflicting text"})
        late["created_at"] = "2030-01-01T00:00:00Z"
        self.load(late, early)
        entry = self.entry()
        self.assertEqual(entry["status"], "conflict")
        self.assertEqual(entry["heads"], ["a-late", "z-early"])
        self.assertEqual(entry["changes"], {})
        self.assertIn("multiple_heads", entry["issues"])
        self.load(record("resolved", supersedes=["z-early", "a-late"], changes={"text": "chosen"}))
        self.assertEqual(self.entry()["status"], "applied")
        self.assertEqual(self.entry()["heads"], ["resolved"])

    def test_shuffled_closed_dag_and_explicit_branch_resolution(self):
        first = record()
        left = record("left", supersedes=["first"])
        right = record("right", supersedes=["first"])
        merge = record("merge", supersedes=["left", "right"], changes={"note": "explicit merge"})
        self.assertEqual(self.load(merge, right, first, left)["inserted"], 4)
        self.assertEqual(self.entry()["heads"], ["merge"])
        self.assertEqual(len(self.entry()["history"]), 4)

    def test_withdrawal_does_not_resurrect_older_revisions_and_can_be_revised(self):
        first = record()
        second = record("second", supersedes=["first"], changes={"kind": "folded"})
        retract = record("withdraw", action="retract", supersedes=["second"], changes={})
        self.load(second, retract, first)
        entry = self.entry()
        self.assertEqual(entry["status"], "withdrawn")
        self.assertEqual(entry["changes"], {})
        self.assertEqual(entry["heads"], ["withdraw"])
        self.load(first)  # Historical replay cannot reactivate this record.
        self.assertEqual(self.entry()["status"], "withdrawn")
        restored = record("restore-first", supersedes=["withdraw"], changes=first["changes"])
        self.load(restored)
        self.assertEqual(self.entry()["changes"], first["changes"])

    def test_retract_of_one_conflicting_head_leaves_conflict(self):
        self.load(record("a"), record("b"))
        self.load(record("withdraw-a", action="retract", supersedes=["a"], changes={}))
        self.assertEqual(self.entry()["status"], "conflict")
        self.load(record("withdraw-all", action="retract", supersedes=["withdraw-a", "b"], changes={}))
        self.assertEqual(self.entry()["status"], "withdrawn")

    def test_every_target_component_participates_in_exact_applicability(self):
        self.load(record())
        variants = []
        for component, key, value in (
                ("source", "sha256", "d" * 64), ("source", "line_start", 2),
                ("basis", "processor_version", "fixture-v2"), ("basis", "code_sha256", "d" * 64),
                ("basis", "value_sha256", "e" * 64), ("automatic", "text", "new automatic"),
                ("automatic", "kind", "cue"), ("editable", "text", False),
                ("editable", "kind", ["cue"]), ("source", "extra", {"provenance": [1, True]}),
                ("basis", "extra", "new rule metadata")):
            changed = target()
            changed[component][key] = value
            variants.append(changed)
        changed = target(scope="changed-scope")
        variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed):
                entry = self.entry(changed)
                self.assertEqual(entry["status"], "needs_review")
                self.assertEqual(entry["changes"], {})
                self.assertIn("target_mismatch", entry["issues"])

    def test_explicit_rebind_to_new_baseline_supersedes_old_target_record(self):
        self.load(record())
        current = target()
        current["basis"]["processor_version"] = "fixture-v2"
        self.load(record("rebind", at=current, supersedes=["first"], changes={"text": "revalidated"}))
        self.assertEqual(self.entry(current)["status"], "applied")
        self.assertEqual(self.entry()["status"], "needs_review")

    def test_mismatched_retract_requires_review_instead_of_automatic_withdrawal(self):
        self.load(record(), record("withdraw", action="retract", supersedes=["first"], changes={}))
        current = target()
        current["automatic"]["text"] = "changed"
        self.assertEqual(self.entry(current)["status"], "needs_review")

    def test_missing_targets_are_orphans_only_in_known_scopes(self):
        missing = target("removed", "story-1")
        unrelated = target("unrelated", "story-2")
        self.load(record("old", at=missing), record("foreign", at=unrelated),
                  record("withdraw-old", at=missing, action="retract", supersedes=["old"], changes={}))
        result = resolve(self.db, [target()])
        self.assertEqual([item["record_id"] for item in result["orphans"]], ["old", "withdraw-old"])
        self.assertEqual(result["by_target"]["segment-1"]["status"], "automatic")
        self.assertEqual(resolve(self.db, [])["orphans"], [])

    def test_note_review_are_allowed_on_uneditable_content_without_claiming_reviewed(self):
        locked = target()
        locked["editable"] = {"text": False, "kind": []}
        self.load(record(at=locked, changes={"note": "资源名不作人物判断", "review": "needs_review"}))
        self.assertEqual(self.entry(locked)["changes"],
                         {"note": "资源名不作人物判断", "review": "needs_review"})
        self.assertEqual(self.entry(locked)["status"], "applied")
        for changes in ({"text": "overridden"}, {"kind": "folded"}, {"review": "reviewed"}):
            with self.subTest(changes=changes), self.assertRaises(CorrectionValidationError):
                self.load(record("invalid", at=locked, changes=changes))

    def test_invalid_records_reject_the_entire_batch_and_preserve_existing_history(self):
        self.load(record())
        invalid = []
        for key, value in (("action", "delete"), ("changes", []), ("changes", {"text": False}),
                           ("changes", {"kind": "invented"}), ("changes", {"speaker": "name"}),
                           ("changes", {"note": 3}), ("supersedes", "first"),
                           ("supersedes", ["first", "first"]), ("created_at", "2026-12-02"),
                           ("created_at", "2026-12-02T01:00:00"), ("created_at", "no date"),
                           ("author", None), ("author", " "), ("reason", []), ("reason", ""),
                           ("record_id", "")):
            changed = record("bad")
            changed[key] = value
            invalid.append(changed)
        for changed in (record("bad", action="retract", changes={}),
                        record("bad", action="retract", changes={"note": "no"}, supersedes=["first"])):
            invalid.append(changed)
        extra = record("bad")
        extra["extra"] = "not in schema"
        invalid.append(extra)
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(CorrectionValidationError):
                self.load(record("valid-but-rolled-back", supersedes=["first"]), bad)
            self.assertEqual(export_bundle(self.db), bundle(record()))

    def test_malformed_targets_and_non_json_values_are_rejected(self):
        invalid = []
        for component, key, value in (
                ("basis", "code_sha256", "short"), ("basis", "processor_version", ""),
                ("automatic", "text", 1), ("editable", "text", 1),
                ("editable", "kind", "cue"), ("editable", "kind", ["cue", "cue"]),
                ("source", "bad", float("nan")), ("source", "bad", (1, 2)),
                ("source", "bad", {1: "lossy key"}), ("source", "bad", "\ud800")):
            changed = target()
            changed[component][key] = value
            invalid.append(changed)
        missing = target()
        del missing["basis"]["value_sha256"]
        invalid.append(missing)
        extra = target()
        extra["derived_line_number"] = 4
        invalid.append(extra)
        cyclic = target()
        cyclic["source"]["cycle"] = cyclic["source"]
        invalid.append(cyclic)
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(CorrectionValidationError):
                self.load(record(at=bad))
        self.assertFalse(self.db.exists())

    def test_invalid_bundle_shape_and_bool_schema_version_are_rejected(self):
        for bad in ({}, {"schema_version": True, "records": []},
                    {"schema_version": 2, "records": []}, {"schema_version": 1, "records": {}},
                    {"schema_version": 1, "records": [], "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(CorrectionValidationError):
                import_bundle(self.db, bad)
        self.assertFalse(self.db.exists())

    def test_json_numbers_must_round_trip_through_browser_without_identity_changes(self):
        for number in (9007199254740992, 9007199254740993, -9007199254740992, 1.0, -0.0, 1.25):
            changed = target()
            changed["source"]["nested"] = {"numbers": [number]}
            with self.subTest(number=number), self.assertRaises(CorrectionValidationError):
                self.load(record(at=changed))
        self.assertFalse(self.db.exists())
        safe = target()
        safe["source"]["nested"] = {"numbers": [9007199254740991, -9007199254740991, 0, True, False]}
        self.load(record(at=safe))
        self.assertEqual(self.entry(safe)["status"], "applied")

    def test_same_id_with_different_content_rejected_in_file_and_against_ledger(self):
        first = record()
        changed = record(changes={"text": "different"})
        with self.assertRaises(CorrectionValidationError):
            self.load(first, changed)
        self.load(first)
        with self.assertRaises(CorrectionValidationError):
            self.load(record("valid-but-rolled-back"), changed)
        self.assertEqual(export_bundle(self.db), bundle(first))

    def test_missing_reference_cross_target_cross_scope_and_cycles_reject_batch(self):
        self.load(record())
        bad_graphs = [
            [record("bad", supersedes=["unknown"])],
            [record("bad", at=target("another"), supersedes=["first"])],
            [record("bad", at=target(scope="another"), supersedes=["first"])],
            [record("bad", supersedes=["bad"])],
            [record("a", supersedes=["b"]), record("b", supersedes=["a"])],
        ]
        for graph in bad_graphs:
            with self.subTest(graph=graph), self.assertRaises(CorrectionValidationError):
                self.load(record("valid-but-rolled-back"), *graph)
            self.assertEqual(export_bundle(self.db), bundle(record()))

    def test_rejected_first_graph_does_not_poison_a_future_valid_import(self):
        with self.assertRaises(CorrectionValidationError):
            self.load(record(supersedes=["missing"]))
        self.assertFalse(self.db.exists())
        self.assertEqual(self.load(record())["inserted"], 1)

    def test_concurrent_import_rechecks_idempotence_and_references_under_lock(self):
        self.load(record())
        revision = record("revision", supersedes=["first"])
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.load(revision), range(2)))
        self.assertEqual(sorted(result["inserted"] for result in results), [0, 1])
        self.assertEqual(self.entry()["heads"], ["revision"])
        conflict_a = record("same-id", supersedes=["revision"], changes={"text": "a"})
        conflict_b = record("same-id", supersedes=["revision"], changes={"text": "b"})

        def attempt(item):
            try:
                self.load(item)
                return "inserted"
            except CorrectionValidationError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, [conflict_a, conflict_b]))
        self.assertEqual(sorted(results), ["inserted", "rejected"])
        self.assertEqual(len(self.entry()["history"]), 3)

    def test_append_record_saves_revises_withdraws_and_restores_across_connections(self):
        first = record()
        self.assertEqual(append_record(self.db, first, expected_heads=()), {
            "inserted": 1, "unchanged": 0, "total": 1, "record_ids": ["first"]})
        second = record("second", supersedes=["first"], changes={"text": "new text"})
        append_record(self.db, second, expected_heads=("first",))
        self.assertEqual(self.entry()["changes"], second["changes"])
        withdrawal = record("withdraw", action="retract", supersedes=["second"], changes={})
        append_record(self.db, withdrawal, expected_heads=["second"])
        self.assertEqual(self.entry()["status"], "withdrawn")
        self.assertEqual(self.entry()["changes"], {})
        restored = record("restored", supersedes=["withdraw"], changes=first["changes"])
        append_record(self.db, restored, expected_heads=["withdraw"])
        self.assertEqual(self.entry()["changes"], first["changes"])
        self.assertEqual(self.entry()["heads"], ["restored"])
        self.assertEqual(len(self.entry()["history"]), 4)

    def test_append_record_stale_node_rejected_without_changing_records_or_reports(self):
        self.load(record())
        register_report(self.db, "prior", [target()])
        expected = self.entry()["heads"]
        append_record(self.db, record("second", supersedes=expected), expected_heads=expected)
        before, counts = export_bundle(self.db), self.counts()
        with self.assertRaises(StaleNodeError) as caught:
            append_record(self.db, record("stale", supersedes=expected), expected_heads=expected)
        self.assertIsInstance(caught.exception, CorrectionError)
        self.assertIsInstance(CorrectionValidationError(), CorrectionError)
        self.assertEqual(export_bundle(self.db), before)
        self.assertEqual(self.counts(), counts)
        self.assertEqual(self.entry()["heads"], ["second"])

    def test_append_record_other_nodes_in_same_scope_do_not_invalidate_snapshot(self):
        self.load(record())
        expected = self.entry()["heads"]
        other = target("another-node")
        append_record(self.db, record("other-first", at=other), expected_heads=[])
        append_record(self.db, record("other-second", at=other, supersedes=["other-first"]),
                      expected_heads=["other-first"])
        append_record(self.db, record("second", supersedes=expected), expected_heads=expected)
        self.assertEqual(self.entry()["heads"], ["second"])
        self.assertEqual(self.entry(other)["heads"], ["other-second"])

    def test_append_record_must_inherit_all_current_heads_with_set_semantics(self):
        self.load(record("left"), record("right"))
        for parents, expected in (([], ["left", "right"]), (["left"], ["left", "right"]),
                                  (["left", "right"], ["left"]), (["left"], ["left"])):
            with self.subTest(parents=parents, expected=expected), self.assertRaises(CorrectionError):
                append_record(self.db, record("invalid", supersedes=parents), expected_heads=expected)
        self.assertEqual(self.entry()["heads"], ["left", "right"])
        merged = record("merged", supersedes=["left", "right"])
        append_record(self.db, merged, expected_heads=("right", "left"))
        self.assertEqual(self.entry()["heads"], ["merged"])

    def test_append_record_replay_cannot_claim_success_after_heads_have_changed(self):
        first = record()
        append_record(self.db, first, expected_heads=[])
        before = export_bundle(self.db)
        with self.assertRaises(StaleNodeError):
            append_record(self.db, deepcopy(first), expected_heads=[])
        self.assertEqual(export_bundle(self.db), before)
        # Supplying the new heads cannot disguise the old record's parent set.
        with self.assertRaises(CorrectionValidationError):
            append_record(self.db, first, expected_heads=["first"])
        second = record("second", supersedes=["first"])
        append_record(self.db, second, expected_heads=["first"])
        with self.assertRaises(StaleNodeError):
            append_record(self.db, first, expected_heads=[])
        with self.assertRaises(StaleNodeError):
            append_record(self.db, second, expected_heads=["first"])
        changed = record("second", supersedes=["first"], changes={"text": "different"})
        with self.assertRaises(CorrectionValidationError):
            append_record(self.db, changed, expected_heads=["first"])
        # Legacy bundle replay remains independently idempotent.
        self.assertEqual(self.load(first, second)["unchanged"], 2)
        self.assertEqual(self.entry()["heads"], ["second"])

    def test_append_record_rejects_bad_heads_records_and_graphs_before_creating_ledger(self):
        for expected in (None, "first", b"first", {"first": True}, {"first"}, [None], [""], ["x", "x"]):
            with self.subTest(expected=expected), self.assertRaises(CorrectionValidationError):
                append_record(self.db, record(), expected_heads=expected)
        invalid = record()
        del invalid["reason"]
        for incoming, expected in ((invalid, []), (record(supersedes=["missing"]), ["missing"]),
                                   (record(supersedes=["first"]), ["first"])):
            with self.subTest(incoming=incoming), self.assertRaises(CorrectionValidationError):
                append_record(self.db, incoming, expected_heads=expected)
        self.assertFalse(self.db.exists())
        append_record(self.db, record(), expected_heads=[])
        self.assertEqual(self.entry()["heads"], ["first"])

    def test_append_record_validates_missing_cross_node_cross_scope_and_invalid_existing_graphs(self):
        self.load(record())
        before = export_bundle(self.db)
        for incoming in (record("bad", supersedes=["missing"]),
                         record("bad", at=target("other"), supersedes=["first"]),
                         record("bad", at=target(scope="other"), supersedes=["first"]),
                         record("bad", supersedes=["bad"])):
            with self.subTest(incoming=incoming), self.assertRaises(CorrectionValidationError):
                append_record(self.db, incoming, expected_heads=incoming["supersedes"])
            self.assertEqual(export_bundle(self.db), before)
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("INSERT INTO correction VALUES ('corrupt', 'x', 'story-1', '{}')")
            connection.commit()
        with self.assertRaises(CorrectionValidationError):
            append_record(self.db, record("valid", supersedes=["first"]), expected_heads=["first"])
        self.assertEqual(self.counts()["correction"], 2)

    def test_append_record_storage_exception_after_insert_rolls_back(self):
        self.load(record())
        register_report(self.db, "unchanged-report", [target()])
        before, counts = export_bundle(self.db), self.counts()
        real_connect = sqlite3.connect

        class InterruptedConnection(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                result = super().execute(sql, parameters)
                if sql.startswith("INSERT INTO correction"):
                    raise sqlite3.OperationalError("fixture failure after append")
                return result

        def interrupted_connect(*args, **kwargs):
            return real_connect(*args, factory=InterruptedConnection, **kwargs)

        with patch.object(corrections_module.sqlite3, "connect", side_effect=interrupted_connect):
            with self.assertRaisesRegex(CorrectionValidationError, "fixture failure after append"):
                append_record(self.db, record("rolled-back", supersedes=["first"]),
                              expected_heads=["first"])
        self.assertEqual(export_bundle(self.db), before)
        self.assertEqual(self.counts(), counts)
        self.assertEqual(self.statuses()["unchanged-report"]["status"], "current")

    def test_append_record_concurrent_processes_allow_only_one_save_for_same_heads(self):
        self.load(record())
        context = multiprocessing.get_context("spawn")
        ready, results = context.Queue(), context.Queue()
        start = context.Event()
        processes = [context.Process(target=append_in_process, args=(
            self.db, record(name, supersedes=["first"]), ready, start, results))
            for name in ("process-left", "process-right")]
        try:
            for process in processes:
                process.start()
            self.assertEqual({ready.get(timeout=10) for _ in processes},
                             {"process-left", "process-right"})
            start.set()
            outcomes = [results.get(timeout=10) for _ in processes]
            for process in processes:
                process.join(timeout=10)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sorted(state for state, _ in outcomes), ["inserted", "stale"])
            winner = next(name for state, name in outcomes if state == "inserted")
            self.assertEqual(self.entry()["heads"], [winner])
            self.assertEqual(len(self.entry()["history"]), 2)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
            ready.close()
            results.close()

    def test_every_ledger_table_blocks_update_delete_and_replace_with_default_pragmas(self):
        self.load(record())
        register_report(self.db, "report-1", [target()])
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
            for table in self.counts():
                for operation in (f"UPDATE {table} SET " + {
                        "correction": "record_id=record_id", "report": "report_id=report_id",
                        "scope_observation": "scope_id=scope_id", "report_dependency": "scope_id=scope_id",
                        }[table], f"DELETE FROM {table}",
                        f"REPLACE INTO {table} SELECT * FROM {table}",
                        f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}"):
                    with self.subTest(sql=operation), self.assertRaises(sqlite3.IntegrityError):
                        connection.execute(operation)
                    connection.rollback()
        self.assertEqual(self.counts(), {"correction": 1, "report": 1,
                                        "scope_observation": 1, "report_dependency": 1})

    def test_wrong_empty_corrupt_or_missing_protection_database_is_rejected(self):
        self.db.parent.mkdir()
        for content in (b"", b"not a sqlite database"):
            self.db.write_bytes(content)
            for operation in (lambda: export_bundle(self.db), lambda: resolve(self.db, [target()]),
                              lambda: report_status(self.db), lambda: self.load(record()),
                              lambda: append_record(self.db, record(), expected_heads=[]),
                              lambda: register_report(self.db, "r", [target()])):
                with self.subTest(content=content), self.assertRaises(CorrectionValidationError):
                    operation()
            self.assertEqual(self.db.read_bytes(), content)
        other = self.root / "other.sqlite3"
        with closing(sqlite3.connect(other)) as connection:
            connection.execute("CREATE TABLE raw_source (text TEXT)")
        with self.assertRaises(CorrectionValidationError):
            import_bundle(other, bundle(record()))
        # A valid ledger with a protection trigger removed is no longer trusted.
        clean = self.root / "clean.sqlite3"
        import_bundle(clean, bundle(record()))
        with closing(sqlite3.connect(clean)) as connection:
            connection.execute("DROP TRIGGER correction_no_delete")
        with self.assertRaises(CorrectionValidationError):
            export_bundle(clean)
        with self.assertRaises(CorrectionValidationError):
            append_record(clean, record("guarded", supersedes=["first"]), expected_heads=["first"])

    def test_resolve_rejects_duplicate_targets_and_does_not_hide_invalid_ledger(self):
        for targets in ([target(), target()], "not targets", {"target": target()}):
            with self.subTest(targets=targets), self.assertRaises(CorrectionValidationError):
                resolve(self.db, targets)
        self.load(record())
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("""INSERT INTO correction VALUES ('corrupt', 'x', 'story-1', '{}')""")
            connection.commit()
        with self.assertRaises(CorrectionValidationError):
            resolve(self.db, [target()])

    def test_report_dependencies_change_on_edit_withdrawal_conflict_and_mismatch(self):
        a, b = target(), target("other-target", "story-2")
        register_report(self.db, "a-original", [a])
        register_report(self.db, "b-original", [b])
        self.load(record())
        self.assertEqual(self.statuses()["a-original"]["status"], "stale")
        self.assertEqual(self.statuses()["b-original"]["status"], "current")
        register_report(self.db, "a-applied", [a])
        self.load(record("withdraw", action="retract", supersedes=["first"], changes={}))
        self.assertEqual(self.statuses()["a-applied"]["stale_scopes"], ["story-1"])
        register_report(self.db, "a-withdrawn", [a])
        self.load(record("branch", changes={}))  # Same automatic text, new explicit decision.
        self.assertEqual(self.entry()["status"], "conflict")
        self.assertEqual(self.statuses()["a-withdrawn"]["status"], "stale")
        register_report(self.db, "a-conflict", [a])
        changed = target()
        changed["basis"]["code_sha256"] = "d" * 64
        self.load(record("mismatch", at=changed, supersedes=["withdraw", "branch"]))
        self.assertEqual(self.entry()["status"], "needs_review")
        self.assertEqual(self.statuses()["a-conflict"]["status"], "stale")
        self.assertEqual(self.statuses()["b-original"]["status"], "current")

    def test_report_source_and_rule_changes_use_latest_registered_baselines(self):
        register_report(self.db, "old", [target()])
        changed = target()
        changed["source"]["sha256"] = "d" * 64
        changed["basis"]["processor_version"] = "fixture-v2"
        self.assertEqual(self.statuses()["old"]["status"], "current")  # Not observed yet.
        register_report(self.db, "new", [changed])
        self.assertEqual(self.statuses()["old"]["status"], "stale")
        self.assertEqual(self.statuses()["new"]["status"], "current")
        # Replaying an old identical registration does not re-observe its baseline.
        before = self.counts()
        replay = register_report(self.db, "old", [target()])
        self.assertEqual(replay["status"], "stale")
        self.assertEqual(self.counts(), before)
        self.assertIn("最近登记", report_status(self.db)["baseline_notice"])

    def test_report_registration_idempotence_rejects_changed_dependencies_or_metadata(self):
        self.load(record())
        metadata = {"rules": "fixture-v1", "source": {"snapshot": "fixed"}}
        first = register_report(self.db, "same-report", [target()], metadata=metadata)
        self.assertEqual(first["heads"], {"story-1": ["first"]})
        before = self.counts()
        self.assertEqual(register_report(self.db, "same-report", [target()], metadata=metadata), first)
        self.assertEqual(self.counts(), before)
        for kwargs in ({"metadata": {"rules": "other"}}, {"targets": [target("other-target")]}):
            args = {"targets": [target()], "metadata": metadata, **kwargs}
            with self.assertRaises(CorrectionValidationError):
                register_report(self.db, "same-report", **args)
            self.assertEqual(self.counts(), before)
        self.load(record("revision", supersedes=["first"]))
        with self.assertRaises(CorrectionValidationError):
            register_report(self.db, "same-report", [target()], metadata=metadata)
        self.assertEqual(self.counts()["report"], 1)

    def test_report_registration_requires_the_snapshot_that_was_rendered(self):
        rendered = resolve(self.db, [target()])
        self.load(record())
        before = self.counts()
        with self.assertRaisesRegex(CorrectionValidationError, "重新构建"):
            register_report(self.db, "stale-render", [target()],
                            expected_scope_states=rendered["scope_states"])
        self.assertEqual(self.counts(), before)  # No report or observation appended.
        current = resolve(self.db, [target()])
        registered = register_report(self.db, "current-render", [target()],
                                     expected_scope_states=current["scope_states"])
        self.assertEqual(registered["status"], "current")
        self.assertEqual(registered["dependencies"], current["scope_states"])
        # Unrelated scopes do not change the rendered scope token.
        self.load(record("foreign", at=target("foreign-target", "story-2")))
        register_report(self.db, "same-scope-new-report", [target()],
                        expected_scope_states=current["scope_states"])

    def test_scope_tokens_include_orphans_and_target_set_but_ignore_other_scopes(self):
        baseline = resolve(self.db, [target()])["scope_states"]
        foreign = target("foreign", "story-2")
        self.load(record("foreign", at=foreign))
        self.assertEqual(resolve(self.db, [target()])["scope_states"], baseline)
        self.load(record("removed", at=target("removed")))
        self.assertNotEqual(resolve(self.db, [target()])["scope_states"], baseline)
        register_report(self.db, "full-scope", [target(), target("new-target")])
        register_report(self.db, "reduced-scope", [target()])
        self.assertEqual(self.statuses()["full-scope"]["status"], "stale")
        self.assertEqual(self.statuses()["reduced-scope"]["status"], "current")

    def test_report_order_is_canonical_and_multiple_scope_dependencies_are_independent(self):
        a, b = target(), target("other", "story-2")
        first = register_report(self.db, "combined", [b, a], metadata={"a": 1, "b": 2})
        self.assertEqual(register_report(self.db, "combined", [a, b], metadata={"b": 2, "a": 1}), first)
        self.load(record("other-edit", at=b))
        entry = self.statuses()["combined"]
        self.assertEqual(entry["stale_scopes"], ["story-2"])
        self.assertEqual(set(entry["dependencies"]), {"story-1", "story-2"})

    def test_bulk_report_registration_commits_full_and_sample_reports_atomically(self):
        a, b = target(), target("other", "story-2")
        reports = [{"report_id": "full", "targets": [a, b], "metadata": {"type": "full"}},
                   {"report_id": "sample-a", "targets": [a], "metadata": None},
                   {"report_id": "sample-b", "targets": [b], "metadata": None}]
        states = resolve(self.db, [a, b])["scope_states"]
        entries = register_reports(self.db, reports, expected_scope_states=states)
        self.assertEqual([entry["report_id"] for entry in entries], ["full", "sample-a", "sample-b"])
        self.assertEqual([entry["status"] for entry in entries], ["current"] * 3)
        before = self.counts()
        self.assertEqual(register_reports(self.db, reports, expected_scope_states=states), entries)
        self.assertEqual(self.counts(), before)
        self.assertEqual(before, {"correction": 0, "report": 3,
                                  "scope_observation": 4, "report_dependency": 4})
        self.load(record())
        statuses = self.statuses()
        self.assertEqual(statuses["full"]["stale_scopes"], ["story-1"])
        self.assertEqual(statuses["sample-a"]["status"], "stale")
        self.assertEqual(statuses["sample-b"]["status"], "current")

    def test_bulk_late_report_id_conflict_does_not_register_earlier_reports_or_observations(self):
        register_report(self.db, "already-used", [target()], metadata={"old": True})
        before = self.counts()
        changed = target()
        changed["basis"]["processor_version"] = "new-rule"
        reports = [{"report_id": "should-rollback", "targets": [changed], "metadata": None},
                   {"report_id": "already-used", "targets": [changed], "metadata": {"new": True}}]
        with self.assertRaises(CorrectionValidationError):
            register_reports(self.db, reports)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.statuses()["already-used"]["status"], "current")
        self.assertNotIn("should-rollback", self.statuses())

    def test_bulk_storage_failure_after_partial_inserts_rolls_back_every_table(self):
        register_report(self.db, "existing", [target()])
        before = self.counts()
        changed = target()
        changed["basis"]["processor_version"] = "new-rule"
        reports = [{"report_id": name, "targets": [changed], "metadata": None}
                   for name in ("new-first", "new-second")]
        real_connect = sqlite3.connect

        class InterruptedConnection(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                if sql.startswith("INSERT INTO report_dependency") and parameters[0] == "new-second":
                    raise sqlite3.OperationalError("fixture interrupted write")
                return super().execute(sql, parameters)

        def interrupted_connect(*args, **kwargs):
            return real_connect(*args, factory=InterruptedConnection, **kwargs)

        with patch.object(corrections_module.sqlite3, "connect", side_effect=interrupted_connect):
            with self.assertRaisesRegex(CorrectionValidationError, "fixture interrupted write"):
                register_reports(self.db, reports)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.statuses()["existing"]["status"], "current")

    def test_bulk_shared_scopes_must_have_identical_complete_target_baselines(self):
        for alternative in ([target("different-target")], [target(), target("extra-target")]):
            reports = [{"report_id": "full", "targets": [target()], "metadata": None},
                       {"report_id": "sample", "targets": alternative, "metadata": None}]
            with self.subTest(alternative=alternative), self.assertRaisesRegex(
                    CorrectionValidationError, "scope 基准不一致"):
                register_reports(self.db, reports)
            self.assertFalse(self.db.exists())
        item = {"report_id": "duplicate", "targets": [target()], "metadata": None}
        with self.assertRaises(CorrectionValidationError):
            register_reports(self.db, [item, item])
        self.assertEqual(register_reports(self.db, []), [])
        self.assertFalse(self.db.exists())

    def test_bulk_expected_union_snapshot_and_concurrent_idempotence_are_checked_under_lock(self):
        a, b = target(), target("other", "story-2")
        reports = [{"report_id": "full", "targets": [a, b], "metadata": None},
                   {"report_id": "sample", "targets": [a], "metadata": None}]
        old_states = resolve(self.db, [a, b])["scope_states"]
        self.load(record())
        before = self.counts()
        with self.assertRaisesRegex(CorrectionValidationError, "重新构建"):
            register_reports(self.db, reports, expected_scope_states=old_states)
        self.assertEqual(self.counts(), before)
        states = resolve(self.db, [a, b])["scope_states"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: register_reports(
                self.db, reports, expected_scope_states=states), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.counts(), {"correction": 1, "report": 2,
                                        "scope_observation": 3, "report_dependency": 3})

    def test_resolve_records_include_closed_orphan_history_from_the_same_snapshot(self):
        removed = target("removed")
        first = record("orphan-first", at=removed)
        second = record("orphan-second", at=removed, supersedes=["orphan-first"])
        self.load(first, second)
        result = resolve(self.db, [target()])
        self.assertEqual(result["records"], [first, second])
        other = self.root / "portable.sqlite3"
        import_bundle(other, {"schema_version": 1, "records": result["records"]})
        self.assertEqual(resolve(other, [target()])["orphans"], result["orphans"])

    def test_read_apis_keep_a_snapshot_when_wal_writer_commits_between_queries(self):
        self.load(record())
        register_report(self.db, "before", [target()])
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        original_load = corrections_module._load_records
        prior = resolve(self.db, [target()])
        wrote = False

        def append_after_read(connection):
            nonlocal wrote
            records = original_load(connection)
            if not wrote:
                wrote = True
                self.load(record("concurrent", supersedes=["first"]))
            return records

        with patch.object(corrections_module, "_load_records", side_effect=append_after_read):
            snapshot = resolve(self.db, [target()])
        self.assertEqual(snapshot, prior)
        self.assertEqual(self.entry()["heads"], ["concurrent"])
        wrote = False

        def register_after_read(connection):
            nonlocal wrote
            records = original_load(connection)
            if not wrote:
                wrote = True
                current = target()
                current["basis"]["processor_version"] = "concurrent-rule"
                register_report(self.db, "concurrent-report", [current])
            return records

        prior_status = report_status(self.db)
        with patch.object(corrections_module, "_load_records", side_effect=register_after_read):
            snapshot_status = report_status(self.db)
        self.assertEqual(snapshot_status, prior_status)
        self.assertEqual(len(report_status(self.db)["reports"]), 2)

    def test_cli_import_export_status_and_exclusive_output_creation(self):
        source = self.root / "corrections.json"
        output = self.root / "export.json"
        source.write_text(json.dumps(bundle(record()), ensure_ascii=False), encoding="utf-8")
        code, stdout, stderr = self.cli("import", "--db", str(self.db), "--input", str(source))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["inserted"], 1)
        code, _, stderr = self.cli("export", "--db", str(self.db), "--output", str(output))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), bundle(record()))
        original = output.read_bytes()
        code, _, stderr = self.cli("export", "--db", str(self.db), "--output", str(output))
        self.assertEqual(code, 1)
        self.assertTrue(stderr)
        self.assertEqual(output.read_bytes(), original)
        register_report(self.db, "cli-report", [target()])
        code, stdout, stderr = self.cli("status", "--db", str(self.db))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["reports"][0]["status"], "current")

    def test_cli_rejects_duplicate_json_keys_invalid_input_and_wrong_db_without_tracebacks(self):
        source = self.root / "bad.json"
        for content in ('{"schema_version":1,"schema_version":1,"records":[]}', "{bad json}",
                        "[" * 2000 + "]" * 2000):
            source.write_text(content, encoding="utf-8")
            code, _, stderr = self.cli("import", "--db", str(self.db), "--input", str(source))
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", stderr)
        self.assertFalse(self.db.exists())
        self.db.parent.mkdir()
        self.db.write_bytes(b"not SQLite")
        code, _, stderr = self.cli("status", "--db", str(self.db))
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", stderr)


if __name__ == "__main__":
    unittest.main()
