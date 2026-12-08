"""逐段识别的排程、证据边界、追加存档与快照增量测试。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from lot import raw, scene_context, scene_cross_file, scene_memory, scene_review


STORY = "zh_CN/gamedata/story/"
TARGET = STORY + "obt/main/target.txt"
CONTEXT = STORY + "obt/main/context.txt"
STABLE = STORY + "obt/main/stable.txt"
REMOVED = STORY + "obt/main/removed.txt"
ADDED = STORY + "obt/main/added.txt"
REPORT = STORY + "obt/main/avg_segment_report.txt"
VERSION = "zh_CN/gamedata/excel/data_version.txt"
TARGET_LINES = ('[name="旅人"] 我回来了。\r\n', "\r\n", "旅人推开门。")
OLD_CONTEXT = '[name="邻居"] 林，你终于回来了。\n'
NEW_CONTEXT = '[name="邻居"] 你终于回来了。\n'
PROCESSOR = "fixture-processor-v1"


class SceneMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw_db = self.root / "raw.sqlite3"
        self.memory_db = self.root / "memory.sqlite3"
        self.files = {
            TARGET: "".join(TARGET_LINES),
            CONTEXT: OLD_CONTEXT,
            STABLE: '[name="来客"] 请坐。\n',
            REMOVED: "旧支线。\n",
            REPORT: "辅助报告。\n",
        }

    def ingest(self, commit, files, *, paths=None):
        source = self.root / f"source-{commit}"
        metadata = self.root / f"metadata-{commit}.json"
        inventory = []
        for relative, text in sorted({**files, VERSION: "fixture-version\n"}.items()):
            location = source / relative
            location.parent.mkdir(parents=True, exist_ok=True)
            content = text.encode("utf-8")
            location.write_bytes(content)
            inventory.append({"path": relative, "size": len(content),
                              "sha256": hashlib.sha256(content).hexdigest()})
        metadata.write_text(json.dumps({
            "schema_version": 1,
            "repo": "https://example.invalid/GameData",
            "commit": commit * 40,
            "commit_date": "2026-11-16T16:02:03+08:00",
            "fetched_at": "2026-11-30T09:52:47+00:00",
            "data_version": "fixture-version",
            "data_version_file": {"path": VERSION, "content": "fixture-version\n"},
            "files": len(inventory),
            "inventory": inventory,
            "sparse_paths": ["zh_CN/gamedata/story", "zh_CN/gamedata/excel"],
        }), encoding="utf-8")
        return raw.ingest(source, metadata, self.raw_db, paths=paths,
                          all_files=paths is None)["snapshot_id"]

    def plan(self, snapshot, *, paths=None, processor=PROCESSOR):
        return scene_memory.plan(self.raw_db, self.memory_db, snapshot,
                                 processor=processor, paths=paths)["plan_id"]

    def coverage(self, plan_id):
        return scene_memory.coverage(self.memory_db, plan_id)

    def jobs(self, plan_id):
        return {row["path"]: row for row in self.coverage(plan_id)["jobs"]}

    def request(self, plan_id, job_id, *, contexts=()):
        return scene_memory.request(self.raw_db, self.memory_db, plan_id, job_id,
                                    context_jobs=contexts)

    def record(self, request, result):
        return scene_memory.record(self.raw_db, self.memory_db, request, result)["result_id"]

    @staticmethod
    def speaker_result(job_id, *, run="fixture-run", person_id=None):
        return {"run": run, "mentions": [{
            "line": 1, "role": "speaker", "person_id": person_id,
            "evidence": [{"job_id": job_id, "line": 1}],
        }]}

    def test_full_plan_requires_importing_all_source_files(self):
        snapshot = self.ingest("a", self.files, paths=[TARGET])
        with self.assertRaises(ValueError):
            self.plan(snapshot)

        sample_id = self.plan(snapshot, paths=[TARGET])
        sample = self.coverage(sample_id)
        self.assertEqual((sample["lines"], sample["pending"], sample["complete"]), (3, 1, 0))
        self.assertEqual(set(self.jobs(sample_id)), {TARGET})

        self.assertEqual(self.ingest("a", self.files), snapshot)
        plan_id = self.plan(snapshot)
        coverage = self.coverage(plan_id)
        self.assertEqual((coverage["lines"], coverage["pending"], coverage["complete"]), (6, 4, 0))
        self.assertEqual(coverage["excluded"], [REPORT])
        self.assertEqual(set(self.jobs(plan_id)), {TARGET, CONTEXT, STABLE, REMOVED})
        self.assertEqual(self.plan(snapshot), plan_id)
        self.assertNotEqual(self.plan(snapshot, processor="fixture-processor-v2"), plan_id)

    def test_review_keeps_competing_proposals_and_hides_outdated_decisions(self):
        plan_id = self.plan(self.ingest("a", self.files))
        jobs = self.jobs(plan_id)
        target, context = jobs[TARGET]["job_id"], jobs[CONTEXT]["job_id"]
        request = self.request(plan_id, target, contexts=[context])
        result = self.record(request, self.speaker_result(target))
        refs = [{"job_id": target, "line": 1}, {"job_id": context, "line": 1}]
        args = (self.memory_db, plan_id)
        self.assertEqual(scene_review.review(*args), [])
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "阅读范围"):
            scene_review.propose(*args, result, 1, "person-lin", refs + [{"job_id": context, "line": 2}], "依据")
        first = scene_review.propose(*args, result, 1, "person-lin", refs, "依据甲")
        other = scene_review.propose(*args, result, 1, "person-qin", refs, "依据乙")
        self.assertEqual(scene_review.propose(*args, result, 1, "person-lin", refs[::-1], "依据甲"), first)
        self.assertEqual(len(scene_memory.lookup(*args)), 1)
        scene_review.decide(*args, first, "accept", "审阅人", "核对过原文")
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "已有接受"):
            scene_review.decide(*args, other, "accept", "审阅人", "其他判断")
        scene_review.decide(*args, other, "reject", "审阅人", "依据不足")
        self.assertEqual({row["action"] for row in scene_review.review(*args)}, {"accept", "reject"})

        newer = self.request(plan_id, target)
        self.record(newer, self.speaker_result(target, run="new-run"))
        self.assertEqual(scene_review.review(*args), [])
        self.assertTrue(all(not row["active"] for row in scene_review.review(*args, include_history=True)))
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "已失效"):
            scene_review.decide(*args, first, "accept", "审阅人", "核对过原文")

    def test_retrieval_uses_dialogue_body_and_handles_neighbor_visibility(self):
        rows = ["[Dialog]\n"] * (scene_memory.WINDOW * 4)
        rows[5] = '[name="旅人"] 我带回了雪原的白花。\n'
        rows[115] = '[name="另一个人"] 雨夜归来。\n'
        rows[230] = '[name="？？？"] 雪原的白花开了吗？\n'
        rows[300] = '[Character(name="雪原的白花")]\n'
        plan_id = self.plan(self.ingest("a", {**self.files, TARGET: "".join(rows)}))
        target = next(j for j in self.coverage(plan_id)["jobs"] if j["path"] == TARGET and j["start"] == 193)
        args = (self.raw_db, self.memory_db, plan_id, target["job_id"])
        ranked = scene_context.rank(*args, lines=[231])
        self.assertEqual(ranked[0]["start"], 1)
        self.assertGreater(ranked[0]["shared_terms"], 0)
        self.assertEqual(ranked[1]["shared_terms"], 0)
        self.assertEqual(scene_context.rank(*args, lines=[231], radius=1)[0]["score"], 0)
        self.assertEqual(scene_context.rank(*args, lines=[231], limit=0), [])
        with self.assertRaises(scene_memory.SceneMemoryError):
            scene_context.rank(*args, lines=[1])

    def test_cross_file_candidates_are_limited_to_plan_and_can_be_read_as_context(self):
        files = {**self.files, TARGET: '[name="？？？"] 请记得雪原的白花。\n',
                 CONTEXT: '[name="林"] 雪原的白花还在。\n',
                 STABLE: '[Character(name="雪原的白花")]\n'}
        snapshot = self.ingest("a", files)
        plan_id = self.plan(snapshot)
        target = self.jobs(plan_id)[TARGET]["job_id"]
        hits = scene_cross_file.rank(self.raw_db, self.memory_db, plan_id, target, lines=[1])
        self.assertEqual([(hit["path"], hit["best_line"]) for hit in hits], [(CONTEXT, 1)])
        request = self.request(plan_id, target, contexts=[hits[0]["job_id"]])
        self.assertEqual(request["inputs"][1]["path"], CONTEXT)
        subset = self.plan(snapshot, paths=[TARGET, STABLE])
        self.assertEqual(scene_cross_file.rank(self.raw_db, self.memory_db, subset, target, lines=[1]), [])

    def test_request_preserves_original_rows_and_marks_the_target(self):
        plan_id = self.plan(self.ingest("a", self.files))
        jobs = self.jobs(plan_id)
        target = jobs[TARGET]
        context = jobs[CONTEXT]
        request = self.request(plan_id, target["job_id"], contexts=[context["job_id"]])
        self.assertEqual(request["plan_id"], plan_id)
        self.assertEqual(request["job_id"], target["job_id"])
        self.assertIsNone(request["previous_result_id"])
        self.assertEqual([entry["job_id"] for entry in request["inputs"]],
                         [target["job_id"], context["job_id"]])
        entry = request["inputs"][0]
        self.assertEqual((entry["path"], entry["start"], entry["end"]), (TARGET, 1, 3))
        self.assertEqual([(row["line"], row["text"], row["raw_name"]) for row in entry["rows"]],
                         [(1, TARGET_LINES[0], "旅人"), (2, TARGET_LINES[1], None),
                          (3, TARGET_LINES[2], None)])
        self.assertEqual(self.request(plan_id, target["job_id"], contexts=[context["job_id"]]),
                         request)

    def test_adjacent_jobs_cover_each_line_once_and_halo_is_only_evidence(self):
        boundary = scene_memory.WINDOW
        files = {TARGET: "无署名。\n" * (boundary - 1) +
                 '[name="旅人"] 你来了。\n[name="邻居"] 是我。\n继续走。\n'}
        plan_id = self.plan(self.ingest("a", files))
        coverage = self.coverage(plan_id)
        jobs = coverage["jobs"]
        self.assertEqual([(job["start"], job["end"]) for job in jobs],
                         [(1, boundary), (boundary + 1, boundary + 2)])
        self.assertEqual(coverage["lines"], boundary + 2)

        job_id = jobs[0]["job_id"]
        request = self.request(plan_id, job_id)
        self.assertIn(boundary + 1, [row["line"] for row in request["inputs"][0]["rows"]])
        mention = {"line": boundary, "role": "speaker", "person_id": None,
                   "evidence": [{"job_id": job_id, "line": boundary},
                                {"job_id": job_id, "line": boundary + 1}]}
        halo_mention = {**mention, "line": boundary + 1}
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "人物出现超出目标范围"):
            self.record(request, {"run": "fixture-run", "mentions": [mention, halo_mention]})
        self.record(request, {"run": "fixture-run", "mentions": [mention]})
        self.assertEqual([job["status"] for job in self.coverage(plan_id)["jobs"]],
                         ["complete", "pending"])

    def test_result_rejects_evidence_outside_requested_inputs_or_their_lines(self):
        plan_id = self.plan(self.ingest("a", self.files))
        jobs = self.jobs(plan_id)
        target = jobs[TARGET]["job_id"]
        context = jobs[CONTEXT]["job_id"]
        request = self.request(plan_id, target, contexts=[context])
        for evidence in (
            {"job_id": jobs[STABLE]["job_id"], "line": 1},
            {"job_id": context, "line": 2},
            {"job_id": target, "line": 0},
        ):
            with self.subTest(evidence=evidence):
                result = self.speaker_result(target, person_id="person-lin")
                result["mentions"][0]["evidence"].append(evidence)
                with self.assertRaisesRegex(scene_memory.SceneMemoryError, "引用不在模型输入中"):
                    self.record(request, result)
                self.assertEqual(self.jobs(plan_id)[TARGET]["status"], "pending")

        result = self.speaker_result(target, person_id="person-lin")
        result["mentions"][0]["evidence"].append({"job_id": context, "line": 1})
        self.record(request, result)
        self.assertEqual(self.jobs(plan_id)[TARGET]["status"], "complete")

    def test_mechanically_known_speaker_requires_one_speaker_result(self):
        plan_id = self.plan(self.ingest("a", self.files), paths=[TARGET])
        target = self.jobs(plan_id)[TARGET]["job_id"]
        request = self.request(plan_id, target)
        result = self.speaker_result(target)
        mention = result["mentions"][0]
        for mentions in ([], [{**mention, "role": "mentioned"}], [mention, deepcopy(mention)]):
            with self.subTest(mentions=mentions):
                with self.assertRaises(ValueError):
                    self.record(request, {**result, "mentions": mentions})
                self.assertEqual(self.jobs(plan_id)[TARGET]["status"], "pending")

        result["mentions"].append({"line": 3, "role": "narrated", "person_id": None,
                                   "evidence": [{"job_id": target, "line": 3}]})
        self.record(request, result)
        coverage = self.coverage(plan_id)
        self.assertEqual((coverage["pending"], coverage["complete"]), (0, 1))

    def test_exact_replay_is_idempotent_and_a_stale_result_cannot_replace_new_head(self):
        plan_id = self.plan(self.ingest("a", self.files), paths=[TARGET, CONTEXT])
        jobs = self.jobs(plan_id)
        job_id = jobs[TARGET]["job_id"]
        stale_request = self.request(plan_id, job_id, contexts=[jobs[CONTEXT]["job_id"]])
        first_request = self.request(plan_id, job_id)
        first_result = self.speaker_result(job_id)
        first_id = self.record(first_request, first_result)
        self.assertEqual(self.record(deepcopy(first_request), deepcopy(first_result)), first_id)

        next_request = self.request(plan_id, job_id)
        self.assertEqual(next_request["previous_result_id"], first_id)
        self.assertNotEqual(next_request["request_id"], first_request["request_id"])
        next_result = self.speaker_result(job_id, run="review-run", person_id="person-lin")
        next_id = self.record(next_request, next_result)
        self.assertNotEqual(first_id, next_id)
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "同一请求已有不同结果"):
            self.record(first_request, self.speaker_result(job_id, run="late-run"))
        with self.assertRaisesRegex(scene_memory.SceneMemoryError, "结果已变化"):
            self.record(stale_request, self.speaker_result(job_id, run="stale-run"))
        self.assertEqual(self.record(first_request, first_result), first_id)
        self.assertEqual(self.request(plan_id, job_id)["previous_result_id"], next_id)
        history = scene_memory.history(self.memory_db, plan_id, job_id)
        self.assertEqual(history["current"], next_id)
        self.assertEqual([(r["id"], r["previous"], r["payload"]) for r in history["results"]],
                         [(first_id, None, first_result), (next_id, first_id, next_result)])

    def test_new_snapshot_reuses_unchanged_jobs_and_retains_old_inputs(self):
        old_id = self.plan(self.ingest("a", self.files))
        old_jobs = self.jobs(old_id)
        target = old_jobs[TARGET]["job_id"]
        old_context = old_jobs[CONTEXT]["job_id"]
        stable = old_jobs[STABLE]["job_id"]
        target_request = self.request(old_id, target, contexts=[old_context])
        target_result = self.record(target_request, self.speaker_result(target, person_id="person-lin"))
        stable_result = self.record(self.request(old_id, stable), self.speaker_result(stable))

        new_files = {**self.files, CONTEXT: NEW_CONTEXT, ADDED: "新增支线。\n"}
        del new_files[REMOVED]
        new_id = self.plan(self.ingest("b", new_files))
        self.assertNotEqual(old_id, new_id)
        new_jobs = self.jobs(new_id)
        self.assertEqual(new_jobs[TARGET]["job_id"], target)
        self.assertEqual(new_jobs[STABLE]["job_id"], stable)
        self.assertNotEqual(new_jobs[CONTEXT]["job_id"], old_context)
        self.assertNotIn(REMOVED, new_jobs)
        self.assertEqual(new_jobs[TARGET]["status"], "pending")
        self.assertEqual(new_jobs[STABLE]["status"], "complete")
        self.assertEqual(self.request(new_id, stable)["previous_result_id"], stable_result)

        delta = scene_memory.delta(self.memory_db, old_id, new_id)
        self.assertEqual(delta["added"], [ADDED])
        self.assertEqual(delta["changed"], [CONTEXT])
        self.assertEqual(delta["removed"], [REMOVED])
        self.assertEqual(delta["affected"], [target])
        self.assertEqual(delta["unresolved"], [stable])

        old_request = self.request(old_id, target, contexts=[old_context])
        self.assertEqual(old_request["previous_result_id"], target_result)
        self.assertEqual(self.jobs(old_id)[TARGET]["status"], "complete")
        self.assertIn(REMOVED, self.jobs(old_id))
        current_context = new_jobs[CONTEXT]["job_id"]
        self.assertEqual(scene_memory.refresh_context(self.memory_db, new_id, target), [current_context])
        self.assertEqual(scene_memory.refresh_context(self.memory_db, new_id, stable), [])
        with self.assertRaises(ValueError):
            self.request(new_id, target, contexts=[old_context])
        new_request = self.request(new_id, target, contexts=[current_context])
        self.assertNotEqual(old_request["inputs"][0]["file_id"], new_request["inputs"][0]["file_id"])
        self.assertEqual(old_request["inputs"][1]["rows"][0]["text"], OLD_CONTEXT)
        self.assertEqual(new_request["inputs"][1]["rows"][0]["text"], NEW_CONTEXT)
        new_history = scene_memory.history(self.memory_db, new_id, target)
        self.assertIsNone(new_history["current"])
        self.assertEqual([entry["id"] for entry in new_history["results"]], [target_result])

        self.assertEqual(scene_memory.lookup(self.memory_db, new_id, "person-lin"), [])
        unresolved = scene_memory.lookup(self.memory_db, new_id)
        self.assertEqual([(r["job_id"], r["result_id"]) for r in unresolved], [(stable, stable_result)])

        reviewed = self.speaker_result(target, run="new-snapshot-review", person_id="person-qin")
        reviewed["mentions"][0]["evidence"].append({"job_id": current_context, "line": 1})
        reviewed_id = self.record(new_request, reviewed)
        matches = scene_memory.lookup(self.memory_db, new_id, "person-qin")
        self.assertEqual([(r["result_id"], r["mention"]) for r in matches],
                         [(reviewed_id, reviewed["mentions"][0])])
        self.assertEqual(matches[0]["inputs"][1]["file_id"], new_request["inputs"][1]["file_id"])
        self.assertEqual([r["result_id"] for r in scene_memory.lookup(self.memory_db, old_id, "person-lin")],
                         [target_result])
        self.assertEqual(scene_memory.lookup(self.memory_db, old_id, "person-qin"), [])
        self.assertEqual(scene_memory.history(self.memory_db, old_id, target)["current"], target_result)


if __name__ == "__main__":
    unittest.main()
