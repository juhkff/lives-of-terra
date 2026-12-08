"""Append candidate speaker identities and human decisions to scene memory."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import scene_memory as memory


def _initialize(conn):
    for statement in (
        """CREATE TABLE IF NOT EXISTS scene_proposal (
            id TEXT PRIMARY KEY, result_id TEXT NOT NULL REFERENCES result(id), line INTEGER NOT NULL,
            person_id TEXT NOT NULL, evidence TEXT NOT NULL, rationale TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS scene_decision (
            proposal_id TEXT PRIMARY KEY REFERENCES scene_proposal(id), action TEXT NOT NULL,
            author TEXT NOT NULL, reason TEXT NOT NULL)""",
        """CREATE INDEX IF NOT EXISTS scene_proposal_target
            ON scene_proposal(result_id,line)""",
    ):
        conn.execute(statement)
    for table in ("scene_proposal", "scene_decision"):
        for op in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_{op} BEFORE {op} ON {table} "
                         "BEGIN SELECT RAISE(ABORT,'append-only'); END")


def _require_current(conn, plan, result):
    memory._plan(conn, plan)
    current, _ = memory._results(conn, plan, result["job_id"])
    head = current.get(result["job_id"])
    memory._need(head is not None and head["id"] == result["id"], "原判断已失效，请重新核对")


def _unresolved_lines(result):
    return {m["line"] for m in json.loads(result["payload"])["mentions"]
            if m["role"] == "speaker" and m["person_id"] is None}


def _append_proposal(conn, result, line, person_id, evidence, rationale):
    memory._need(type(line) is int and isinstance(person_id, str) and person_id.strip()
                 and isinstance(rationale, str) and rationale.strip(), "须填写目标行、人物 ID 与推断依据")
    memory._need(line in _unresolved_lines(result), "目标须为待确认发言")
    ranges = {i["job_id"]: (i["read_start"], i["read_end"]) for i in json.loads(result["inputs"])}
    memory._need(isinstance(evidence, list) and bool(evidence), "推断须引用原文")
    for ref in evidence:
        memory._need(isinstance(ref, dict) and set(ref) == {"job_id", "line"}
                     and isinstance(ref["job_id"], str) and ref["job_id"] in ranges
                     and type(ref["line"]) is int, "无效引用")
        start, end = ranges[ref["job_id"]]
        memory._need(start <= ref["line"] <= end, "引用不在原判断的阅读范围中")
    memory._need({"job_id": result["job_id"], "line": line} in evidence, "须引用目标发言")
    refs = [{"job_id": job, "line": number}
            for job, number in sorted({(ref["job_id"], ref["line"]) for ref in evidence})]
    proposal = memory._id("proposal", [result["id"], line, person_id, refs, rationale])
    _initialize(conn)
    conn.execute("INSERT OR IGNORE INTO scene_proposal VALUES(?,?,?,?,?,?)",
                 (proposal, result["id"], line, person_id, memory._json(refs), rationale))
    return proposal


def propose(db, plan, result_id, line, person_id, evidence, rationale):
    with memory._memory(db, write=True) as conn:
        result = conn.execute("SELECT * FROM result WHERE id=?", (result_id,)).fetchone()
        memory._need(result is not None, "找不到原判断")
        _require_current(conn, plan, result)
        return _append_proposal(conn, result, line, person_id, evidence, rationale)


class _DecisionConflict(memory.SceneMemoryError):
    """The proposal or target already has a decision."""


def _append_decision(conn, result_id, line, proposal, action, author, reason, *, allow_replay=True):
    memory._need(action in ("accept", "reject") and isinstance(author, str) and author.strip()
                 and isinstance(reason, str) and reason.strip(), "须填写复核选择、人员和理由")
    previous = conn.execute("SELECT action,author,reason FROM scene_decision WHERE proposal_id=?",
                            (proposal,)).fetchone()
    if previous:
        if allow_replay and tuple(previous) == (action, author, reason):
            return
        raise _DecisionConflict("该推断已有复核记录")
    if action == "accept":
        overlap = conn.execute("""SELECT 1 FROM scene_proposal p JOIN scene_decision d ON d.proposal_id=p.id
            WHERE p.result_id=? AND p.line=? AND d.action='accept'""", (result_id, line)).fetchone()
        if overlap is not None:
            raise _DecisionConflict("该行已有接受的身份，请先提交新的模型结果以开启复核")
    conn.execute("INSERT INTO scene_decision VALUES(?,?,?,?)", (proposal, action, author, reason))


def decide(db, plan, proposal, action, author, reason):
    with memory._memory(db, write=True) as conn:
        _initialize(conn)
        row = conn.execute("""SELECT result.*, p.line FROM scene_proposal p JOIN result ON result.id=p.result_id
            WHERE p.id=?""", (proposal,)).fetchone()
        memory._need(row is not None, "找不到推断记录")
        _require_current(conn, plan, row)
        _append_decision(conn, row["id"], row["line"], proposal, action, author, reason)


def review(db, plan, *, include_history=False):
    with memory._memory(db) as conn:
        memory._plan(conn, plan)
        if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name='scene_proposal'").fetchone():
            return []
        current, _ = memory._results(conn, plan)
        rows = conn.execute("""SELECT p.*, r.inputs, r.job_id, d.action, d.author, d.reason
            FROM scene_proposal p JOIN result r ON r.id=p.result_id
            JOIN job j ON j.id=r.job_id AND j.plan_id=?
            JOIN plan origin ON origin.id=r.plan_id JOIN plan requested ON requested.id=j.plan_id
            LEFT JOIN scene_decision d ON d.proposal_id=p.id
            WHERE origin.rowid<=requested.rowid AND (origin.full OR origin.id=requested.id)
            ORDER BY j.path,p.line,p.id""", (plan,))
        output = []
        for row in rows:
            head = current.get(row["job_id"])
            active = head is not None and head["id"] == row["result_id"]
            if active or include_history:
                output.append(dict(row) | {"active": active, "evidence": json.loads(row["evidence"]),
                                           "inputs": json.loads(row["inputs"])})
        return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-db", required=True)
    parser.add_argument("plan")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("--history", action="store_true")
    add = commands.add_parser("propose")
    add.add_argument("result")
    add.add_argument("line", type=int)
    add.add_argument("person_id")
    add.add_argument("evidence", type=Path)
    add.add_argument("--reason", required=True)
    verdict = commands.add_parser("decide")
    verdict.add_argument("proposal")
    verdict.add_argument("action", choices=("accept", "reject"))
    verdict.add_argument("--author", required=True)
    verdict.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            output = review(args.memory_db, args.plan, include_history=args.history)
        elif args.command == "propose":
            output = {"proposal": propose(args.memory_db, args.plan, args.result, args.line, args.person_id,
                                          json.loads(args.evidence.read_text(encoding="utf-8")), args.reason)}
        else:
            decide(args.memory_db, args.plan, args.proposal, args.action, args.author, args.reason)
            output = {"proposal": args.proposal, "action": args.action}
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
