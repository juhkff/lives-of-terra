"""Exercise scene speaker review against temporary source and memory databases."""

from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from lot import scene_memory, scene_review
from lot.scene_review_web import SceneReviewService, SceneReviewWebError
from lot.speaker_editor import SpeakerEditor
import test_scene_memory as fixture


class SceneReviewWebTests(unittest.TestCase):
    def setUp(self):
        corpus = fixture.SceneMemoryTests()
        corpus.setUp()
        self.addCleanup(corpus.doCleanups)
        self.corpus = corpus
        self.raw_db = corpus.raw_db
        self.memory_db = corpus.memory_db
        corpus.files[fixture.TARGET] = ('[name="旅人"] 我回来了。\r\n'
                                        '[name="来客"] 请进。\r\n'
                                        '[name="邻居"] 谁在外面？\r\n' + '\r\n' * 117)
        self.snapshot = corpus.ingest("a", corpus.files)
        self.plan_id = corpus.plan(self.snapshot)
        targets = [job for job in corpus.coverage(self.plan_id)["jobs"] if job["path"] == fixture.TARGET]
        self.target, self.next_target = (job["job_id"] for job in targets)
        self.context = corpus.jobs(self.plan_id)[fixture.CONTEXT]["job_id"]
        self.request = corpus.request(self.plan_id, self.target, contexts=[self.context])
        self.result = corpus.record(self.request, self.model_result())
        self.people = {"person-lin": "林", "person-qin": "秦"}
        self.service = SceneReviewService(self.raw_db, self.memory_db, self.plan_id, self.people,
                                          "审阅人", "csrf-fixture")

    def model_result(self):
        return {"run": "fixture-run", "mentions": [
            {"line": line, "role": role, "person_id": person,
             "evidence": [{"job_id": self.target, "line": line}]}
            for line, role, person in ((1, "speaker", None), (2, "speaker", None),
                                       (3, "speaker", "person-qin"), (4, "narrated", None))]}

    def assert_status(self, status, method, *args):
        with self.assertRaises(SceneReviewWebError) as error:
            method(*args)
        self.assertEqual(error.exception.status, status)

    def proposal(self, line=1, person="person-lin"):
        return scene_review.propose(self.memory_db, self.plan_id, self.result, line, person,
                                    [{"job_id": self.target, "line": line}], "候选依据")

    def assignment(self, person="person-lin"):
        return {"action": "assign", "person_id": person, "reason": "核对语境",
                "evidence": [{"job_id": self.target, "line": 1}, {"job_id": self.context, "line": 1}]}

    def test_index_and_detail_show_only_unresolved_speakers_and_exact_archived_rows(self):
        index = self.service.list_items()
        self.assertEqual(index["csrf_token"], "csrf-fixture")
        self.assertEqual(index["people"], [{"id": "person-lin", "label": "林"},
                                           {"id": "person-qin", "label": "秦"}])
        self.assertEqual([(row["line"], row["status"], row["proposals"]) for row in index["items"]],
                         [(1, "pending", []), (2, "pending", [])])
        self.assertEqual(index["items"][0]["text"], '[name="旅人"] 我回来了。\r\n')
        detail = self.service.detail(self.result, 1)
        inputs = detail.pop("inputs")
        self.assertEqual(detail, index["items"][0])
        self.assertEqual(inputs, [{key: ref[key] for key in ("job_id", "file_id", "path", "sha")} | {
            "rows": [{"line": row["line"], "text": row["text"]} for row in ref["rows"]]}
            for ref in self.request["inputs"]])
        self.assertEqual(inputs[0]["rows"][-1]["line"], 112)
        for line in (True, 0, 3, 4, 97):
            self.assert_status(404, self.service.detail, self.result, line)
        with scene_memory._memory(self.memory_db) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_schema WHERE name='scene_proposal'").fetchone())

    def test_context_pages_past_scene_input_and_stops_at_file_boundaries(self):
        service = SpeakerEditor(SimpleNamespace(db=self.raw_db), self.service)
        ref = self.request['inputs'][0]
        end_of_input = ref['rows'][-1]['line']
        beyond = service.context(ref['file_id'], end_of_input, 'after')
        self.assertEqual(beyond['sha'], ref['sha'])
        self.assertEqual(beyond['rows'], [{'line': n, 'text': '\r\n'} for n in (113, 114, 115)])
        self.assertEqual([row['line'] for row in service.context(ref['file_id'], 115, 'before')['rows']],
                         [112, 113, 114])
        self.assertEqual(service.context(ref['file_id'], 1, 'before')['rows'], [])
        self.assertEqual(service.context(ref['file_id'], 119, 'after')['rows'], [{'line': 120, 'text': '\r\n'}])
        self.assertEqual(service.context(ref['file_id'], 120, 'after')['rows'], [])
        self.assert_status(404, service.context, 'missing-file', 1, 'after')
        self.assert_status(400, service.context, ref['file_id'], 1, 'next')

    def test_reject_preserves_pending_and_accept_preserves_candidate_and_decision(self):
        rejected = self.proposal(person="unknown-id")
        decision = {"action": "accept", "proposal_id": rejected, "reason": "同意"}
        self.assert_status(400, self.service.change, self.result, 1, decision)
        detail = self.service.change(self.result, 1, decision | {"action": "reject", "reason": "人名未确认"})
        self.assertEqual((detail["person_id"], detail["status"]), (None, "pending"))
        accepted = self.proposal()
        self.assert_status(404, self.service.change, self.result, 2, decision | {"proposal_id": accepted})
        saved = self.service.change(self.result, 1, decision | {"proposal_id": accepted})
        self.assertEqual((saved["person_id"], saved["status"]), ("person-lin", "accepted"))
        proposals = {proposal["id"]: proposal for proposal in saved["proposals"]}
        self.assertEqual(proposals[accepted], {"id": accepted, "person_id": "person-lin", "action": "accept",
                                              "author": "审阅人", "reason": "同意", "rationale": "候选依据",
                                              "evidence": [{"job_id": self.target, "line": 1}]})
        self.assertEqual(proposals[rejected]["action"], "reject")
        self.assert_status(409, self.service.change, self.result, 1, decision | {"proposal_id": accepted})
        self.assert_status(409, self.service.change, self.result, 1, self.assignment("person-qin"))

    def test_assignment_requires_catalog_reason_and_exact_evidence(self):
        request = self.assignment()
        invalid_requests = [None, {}, request | {"reason": " \n"}, request | {"person_id": "other"},
                            request | {"author": "伪造"}, request | {"evidence": []},
                            request | {"evidence": request["evidence"][1:]}]
        invalid_requests.extend(request | {"evidence": request["evidence"] + [reference]} for reference in (
            {"job_id": self.context, "line": 2}, {"job_id": self.target, "line": 113},
            {"job_id": self.next_target, "line": 97}, {"job_id": self.target, "line": True},
            {"job_id": self.target, "line": 1, "file_id": "spoof"}))
        for invalid in invalid_requests:
            self.assert_status(400, self.service.change, self.result, 1, invalid)
        self.assertEqual(scene_review.review(self.memory_db, self.plan_id), [])
        updated = self.service.change(self.result, 1, request)
        self.assertEqual(updated["status"], "accepted")
        self.assertEqual(updated["person_id"], "person-lin")
        self.assertEqual(self.service.list_items()["items"][0]["proposals"], updated["proposals"])
        self.assertEqual(self.service.detail(self.result, 1), updated)

    def test_atomic_assignment_rolls_back_if_decision_fails(self):
        with patch.object(scene_review, "_append_decision", side_effect=scene_review._DecisionConflict("失败")):
            self.assert_status(409, self.service.change, self.result, 1, self.assignment())
        self.assertEqual(scene_review.review(self.memory_db, self.plan_id), [])

    def test_reuse_exact_line_blocks_duplicate_and_rechecks_after_withdrawal(self):
        key = (self.request['inputs'][0]['file_id'], 1)
        confirmation = {'person_id': 'person-lin', 'label': '林'}
        confirmations = {('other-version', 2): confirmation,
                         (self.request['inputs'][1]['file_id'], 2): confirmation}
        self.service.confirmed_speakers = lambda: confirmations
        self.assertEqual(self.service.detail(self.result, 1)['status'], 'pending')
        confirmations[key] = confirmation
        index = self.service.list_items()['items']
        self.assertEqual([(row['line'], row['status']) for row in index], [(1, 'accepted'), (2, 'pending')])
        self.assertEqual(self.service.detail(self.result, 1)['person_confirmation'], confirmation)
        self.assert_status(409, self.service.change, self.result, 1, self.assignment())
        self.assertEqual(scene_review.review(self.memory_db, self.plan_id), [])
        del confirmations[key]
        self.assertEqual(self.service.detail(self.result, 1)['status'], 'pending')
        self.service.change(self.result, 1, self.assignment('person-qin'))
        confirmations[key] = confirmation
        detail = self.service.detail(self.result, 1)
        self.assertTrue(detail['attribution_conflict'])
        self.assertEqual((detail['status'], detail['person_id']), ('pending', None))
        del confirmations[key]
        self.assertEqual(self.service.detail(self.result, 1)['person_id'], 'person-qin')

    def test_two_reviewers_can_only_assign_one_identity(self):
        rendezvous = threading.Barrier(2)

        def race(person):
            rendezvous.wait(timeout=5)
            try:
                self.service.change(self.result, 1, self.assignment(person))
            except SceneReviewWebError as exc:
                return exc.status
            return 200

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(race, sorted(self.people))), [200, 409])
        rows = scene_review.review(self.memory_db, self.plan_id)
        self.assertEqual([row["action"] for row in rows], ["accept"])

    def test_new_results_and_scope_hide_old_targets(self):
        other_plan = self.corpus.plan(self.snapshot, paths=[fixture.CONTEXT])
        other = SceneReviewService(self.raw_db, self.memory_db, other_plan, self.people, "审阅人", "csrf-fixture")
        self.assert_status(404, other.detail, self.result, 1)
        self.assertEqual(other.list_items()["items"], [])
        later = self.corpus.request(self.plan_id, self.target, contexts=[self.context])
        result = self.corpus.record(later, self.model_result() | {"run": "newer-run"})
        self.assert_status(409, self.service.detail, self.result, 1)
        self.assert_status(409, self.service.change, self.result, 1, self.assignment())
        self.assertEqual({item["result_id"] for item in self.service.list_items()["items"]}, {result})

    def test_reused_head_displays_file_ids_from_the_original_request(self):
        snapshot = self.corpus.ingest("b", {**self.corpus.files, fixture.STABLE: "下一版的无关文件。\n"})
        plan_id = self.corpus.plan(snapshot)
        newer_target = next(job for job in self.corpus.coverage(plan_id)["jobs"] if job["job_id"] == self.target)
        later_request = self.corpus.request(plan_id, newer_target["job_id"], contexts=[self.context])
        service = SceneReviewService(self.raw_db, self.memory_db, plan_id, self.people, "审阅人", "csrf-fixture")
        shown = service.detail(self.result, 1)["inputs"]
        self.assertEqual(shown[0]["file_id"], self.request["inputs"][0]["file_id"])
        self.assertNotEqual(shown[0]["file_id"], later_request["inputs"][0]["file_id"])
        self.assertEqual(shown[0]["sha"], later_request["inputs"][0]["sha"])


if __name__ == "__main__":
    unittest.main()
