"""Read and review unresolved scene speakers in a single configured plan."""

from collections import defaultdict
import json

from . import scene_memory as memory, scene_review as review


class SceneReviewWebError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _proposal_index(conn, result_ids):
    proposals = defaultdict(list)
    if not result_ids or not conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='scene_proposal' AND type='table'"
    ).fetchone():
        return proposals
    # Stay within SQLite's bind parameter limit while using scene_proposal_target.
    for start in range(0, len(result_ids), 500):
        batch = result_ids[start:start + 500]
        placeholders = ",".join("?" for _ in batch)
        for row in conn.execute(f"""SELECT p.*, d.action, d.author, d.reason
            FROM scene_proposal p LEFT JOIN scene_decision d ON d.proposal_id=p.id
            WHERE p.result_id IN ({placeholders}) ORDER BY p.result_id,p.line,p.id""", batch):
            proposal = {key: row[key] for key in ("id", "person_id", "action", "author", "reason", "rationale")}
            proposal["evidence"] = json.loads(row["evidence"])
            proposals[row["result_id"], row["line"]].append(proposal)
    return proposals


def _raw_rows(conn, ref, lines=None):
    params = (ref["file_id"], ref["path"], ref["sha"])
    if lines is None:
        clause = "l.line_number BETWEEN ? AND ?"
        params += (ref["read_start"], ref["read_end"])
        expected = set(range(ref["read_start"], ref["read_end"] + 1))
    else:
        # The target is a single window. Read only its unresolved speaker lines for the index.
        clause = "l.line_number IN (" + ",".join("?" for _ in lines) + ")"
        params += tuple(lines)
        expected = lines
    rows = {number: text.decode("utf-8") for number, text in conn.execute(f"""
        SELECT l.line_number, substr(f.raw_bytes, l.byte_start + 1, l.byte_end - l.byte_start)
        FROM source_line l JOIN source_file f USING(file_id)
        WHERE l.file_id=? AND f.path=? AND f.sha256=? AND {clause} ORDER BY l.line_number
        """, params)}
    if rows.keys() != expected:
        raise SceneReviewWebError(500, "原判断的原文版本或行地址不完整")
    return rows


def _item(result_id, line, path, text, proposals, confirmation, file_id):
    accepted = next((proposal for proposal in proposals if proposal["action"] == "accept"), None)
    conflict = bool(confirmation and accepted and confirmation["person_id"] != accepted["person_id"])
    effective = None if conflict else confirmation or accepted
    return {"result_id": result_id, "line": line, "path": path, "text": text, "file_id": file_id,
            "status": "accepted" if effective else "pending",
            "person_id": effective["person_id"] if effective else None, "proposals": proposals,
            "person_confirmation": confirmation, "attribution_conflict": conflict}


class SceneReviewService:
    def __init__(self, db, memory_db, plan_id, people, author, token, *, confirmed_speakers=None):
        self.db = db
        self.memory_db = memory_db
        self.plan_id = plan_id
        self.people = dict(people)
        self.author = author
        self.token = token
        self.confirmed_speakers = confirmed_speakers or dict

    def list_items(self):
        items = []
        confirmations = self.confirmed_speakers()
        with memory._memory(self.memory_db) as conn, memory._source(self.db) as source:
            memory._plan(conn, self.plan_id)
            current, _ = memory._results(conn, self.plan_id)
            targets = [(row, lines) for row in current.values() if (lines := review._unresolved_lines(row))]
            proposals = _proposal_index(conn, [row["id"] for row, _ in targets])
            for row, lines in targets:
                ref = json.loads(row["inputs"])[0]
                for line, text in _raw_rows(source, ref, lines).items():
                    items.append(_item(row["id"], line, ref["path"], text, proposals[row["id"], line],
                                       confirmations.get((ref["file_id"], line)), ref["file_id"]))
        return {"configured": True, "csrf_token": self.token,
                "items": sorted(items, key=lambda item: (item["path"], item["line"], item["result_id"])),
                "people": [{"id": pid, "label": label} for pid, label in sorted(self.people.items())]}

    def _target(self, conn, result_id, line):
        if not isinstance(result_id, str) or type(line) is not int or line < 1:
            raise SceneReviewWebError(404, "找不到待确认发言")
        result = conn.execute("""SELECT r.* FROM result r JOIN job j ON j.id=r.job_id AND j.plan_id=?
            JOIN plan origin ON origin.id=r.plan_id JOIN plan requested ON requested.id=j.plan_id
            WHERE r.id=? AND origin.rowid<=requested.rowid AND (origin.full OR origin.id=requested.id)
            """, (self.plan_id, result_id)).fetchone()
        if result is None or line not in review._unresolved_lines(result):
            raise SceneReviewWebError(404, "找不到待确认发言")
        try:
            review._require_current(conn, self.plan_id, result)
        except memory.SceneMemoryError as exc:
            raise SceneReviewWebError(409, str(exc)) from exc
        return result

    def _detail(self, conn, result, line, confirmation):
        result_id = result["id"]
        proposals = _proposal_index(conn, [result_id])[result_id, line]
        inputs = []
        with memory._source(self.db) as source:
            for ref in json.loads(result["inputs"]):
                rows = [{"line": number, "text": text} for number, text in _raw_rows(source, ref).items()]
                inputs.append({key: ref[key] for key in ("job_id", "path", "file_id", "sha")} | {"rows": rows})
        target = inputs[0]
        text = next(row["text"] for row in target["rows"] if row["line"] == line)
        return _item(result_id, line, target["path"], text, proposals, confirmation, target["file_id"]) | {"inputs": inputs}

    def _confirmation(self, result, line):
        primary = json.loads(result["inputs"])[0]
        return self.confirmed_speakers().get((primary["file_id"], line))

    def detail(self, result_id, line):
        with memory._memory(self.memory_db) as conn:
            result = self._target(conn, result_id, line)
            return self._detail(conn, result, line, self._confirmation(result, line))

    def change(self, result_id, line, request):
        if not isinstance(request, dict):
            raise SceneReviewWebError(400, "复核请求须为对象")
        action = request.get("action")
        if action == "assign":
            fields = {"action", "person_id", "reason", "evidence"}
        elif action in ("accept", "reject"):
            fields = {"action", "proposal_id", "reason"}
        else:
            raise SceneReviewWebError(400, "无效的复核操作")
        if set(request) != fields:
            raise SceneReviewWebError(400, "复核请求字段不符")
        reason = request["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise SceneReviewWebError(400, "须填写复核理由")
        reason = reason.strip()
        try:
            reason.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise SceneReviewWebError(400, "复核理由包含无效字符") from exc

        # BEGIN IMMEDIATE serializes validation against CLI users and other HTTP requests.
        with memory._memory(self.memory_db, write=True) as conn:
            result = self._target(conn, result_id, line)
            if self._confirmation(result, line):
                raise SceneReviewWebError(409, "该行已有人物归属更正，请到「人物归属」核对。")
            existing = _proposal_index(conn, [result_id])[result_id, line]
            try:
                if action == "assign":
                    if any(proposal["action"] == "accept" for proposal in existing):
                        raise SceneReviewWebError(409, "该行已有接受的身份，请重新打开核对")
                    person = request["person_id"]
                    if not isinstance(person, str) or person not in self.people:
                        raise SceneReviewWebError(400, "请选择人物目录中的人物")
                    proposal_id = review._append_proposal(conn, result, line, person, request["evidence"], reason)
                    action = "accept"
                else:
                    proposal_id = request["proposal_id"]
                    proposal = next((item for item in existing if item["id"] == proposal_id), None)
                    if proposal is None:
                        raise SceneReviewWebError(404, "该发言没有此推断记录")
                    if action == "accept" and proposal["person_id"] not in self.people:
                        raise SceneReviewWebError(400, "推断人物不在人物目录中")
                review._append_decision(conn, result_id, line, proposal_id, action, self.author, reason,
                                        allow_replay=False)
            except review._DecisionConflict as exc:
                raise SceneReviewWebError(409, str(exc)) from exc
            except memory.SceneMemoryError as exc:
                raise SceneReviewWebError(400, str(exc)) from exc
            return self._detail(conn, result, line, None)
