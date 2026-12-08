"""Append-only scene reading jobs and evidence-backed model observations."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from . import raw
from .compact_corpus import _source_role

APPLICATION_ID = 0x4C4F544D
VERSION = 1
WINDOW = 96
HALO = 16
SCHEMA = """
CREATE TABLE plan (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, repo TEXT NOT NULL,
                   processor TEXT NOT NULL, excluded TEXT NOT NULL, full INTEGER NOT NULL);
CREATE TABLE source (plan_id TEXT NOT NULL REFERENCES plan(id), path TEXT NOT NULL,
                     file_id TEXT NOT NULL, sha TEXT NOT NULL, lines INTEGER NOT NULL,
                     PRIMARY KEY(plan_id,path));
CREATE TABLE job (plan_id TEXT NOT NULL, id TEXT NOT NULL, path TEXT NOT NULL,
                  start INTEGER NOT NULL, end INTEGER NOT NULL,
                  PRIMARY KEY(plan_id,id), FOREIGN KEY(plan_id,path) REFERENCES source(plan_id,path));
CREATE TABLE result (seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                     plan_id TEXT NOT NULL, job_id TEXT NOT NULL, request_id TEXT UNIQUE NOT NULL,
                     inputs TEXT NOT NULL, previous TEXT, payload TEXT NOT NULL,
                     FOREIGN KEY(plan_id,job_id) REFERENCES job(plan_id,id));
CREATE INDEX result_job ON result(job_id,seq);
"""


class SceneMemoryError(ValueError):
    """Invalid source, job, or model response."""


def _need(condition, message):
    if not condition:
        raise SceneMemoryError(message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _id(kind, value):
    return kind + "_" + hashlib.sha256(_json(value).encode()).hexdigest()


@contextmanager
def _source(db):
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        raw._check_database(conn)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn


@contextmanager
def _memory(db, write=False):
    uri = Path(db).resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA recursive_triggers=ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            app = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if write and app == version == 0 and not conn.execute("SELECT 1 FROM sqlite_schema").fetchone():
                for statement in SCHEMA.strip().split(";"):
                    if statement.strip():
                        conn.execute(statement)
                for table in ("plan", "source", "job", "result"):
                    for op in ("UPDATE", "DELETE"):
                        conn.execute(f"CREATE TRIGGER {table}_{op} BEFORE {op} ON {table} "
                                     "BEGIN SELECT RAISE(ABORT,'append-only'); END")
                conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
                conn.execute(f"PRAGMA user_version={VERSION}")
            else:
                _need((app, version) == (APPLICATION_ID, VERSION), "识别库标记或版本错误")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _inventory(conn, snapshot_id, paths):
    row = conn.execute("SELECT repo, inventory_sha256, metadata_json FROM snapshot WHERE snapshot_id=?",
                       (snapshot_id,)).fetchone()
    _need(row is not None, "找不到原文快照")
    repo, digest, metadata = row
    document, inventory, checked_digest = raw._metadata_document(json.loads(metadata, object_pairs_hook=raw._unique_object))
    _need(digest == checked_digest, "原文清单摘要不符")
    normalized_repo = document["repo"].removesuffix("/").removesuffix(".git")
    _need(repo == normalized_repo and snapshot_id == raw._identity("snapshot", repo, document["commit"]),
          "原文快照标识不符")
    story = {p: v for p, v in inventory.items() if p.startswith(raw.STORY_PREFIX) and p.endswith(".txt")}
    _need(bool(story), "原文清单没有剧情文件")
    selected = set(story) if paths is None else set(paths)
    _need(bool(selected) and selected <= story.keys(), "选择范围不在原文剧情清单内")
    stored = {p: (fid, sha, size, count) for p, fid, sha, size, count in conn.execute(
        "SELECT path,file_id,sha256,size,line_count FROM source_file WHERE snapshot_id=? AND path GLOB ?",
        (snapshot_id, raw.STORY_PREFIX + "*.txt"))}
    _need(stored.keys() <= story.keys() and selected <= stored.keys(), "剧情原文库覆盖不完整或清单不符")
    spans = {fid: (count, first, last) for fid, count, first, last in conn.execute("""
        SELECT file_id,COUNT(*),MIN(line_number),MAX(line_number)
        FROM source_file JOIN source_line USING(file_id)
        WHERE snapshot_id=? AND path GLOB ? GROUP BY file_id
    """, (snapshot_id, raw.STORY_PREFIX + "*.txt"))}
    excluded, files = [], []
    for p in sorted(selected):
        fid, sha, size, count = stored[p]
        _need((sha, size) == (story[p]["sha256"], story[p]["size"]), f"原文文件不符: {p}")
        if _source_role(p) == "auxiliary_report":
            excluded.append(p)
        else:
            expected = (count, 1, count) if count else (0, None, None)
            _need(spans.get(fid, (0, None, None)) == expected, f"原文行覆盖不完整: {p}")
            files.append((p, fid, sha, count))
    return repo, files, excluded


def plan(raw_db, memory_db, snapshot_id, *, processor: str, paths=None) -> dict:
    """Freeze the complete layout or an explicit sample against a raw snapshot."""
    _need(isinstance(processor, str) and bool(processor.strip()), "须指定模型和提示词版本")
    implementation = [hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                      for name in ("scene_memory.py", "raw.py", "compact_corpus.py")]
    with _source(raw_db) as conn:
        repo, files, excluded = _inventory(conn, snapshot_id, paths)
    basis = (repo, processor, implementation, WINDOW, HALO)
    plan_id = _id("plan", [snapshot_id, basis, files, excluded, paths is None])
    with _memory(memory_db, write=True) as conn:
        if not conn.execute("SELECT 1 FROM plan WHERE id=?", (plan_id,)).fetchone():
            conn.execute("INSERT INTO plan VALUES(?,?,?,?,?,?)",
                         (plan_id, snapshot_id, repo, processor, _json(excluded), paths is None))
            conn.executemany("INSERT INTO source VALUES(?,?,?,?,?)", ((plan_id, *f) for f in files))
            conn.executemany("INSERT INTO job VALUES(?,?,?,?,?)", (
                (plan_id, _id("job", [basis, path, digest, start, end]), path, start, end)
                for path, _, digest, count in files for start in range(1, count + 1, WINDOW)
                for end in [min(start + WINDOW - 1, count)]))
    return {"plan_id": plan_id, "files": len(files), "lines": sum(f[3] for f in files), "excluded": excluded}


def _plan(conn, plan_id):
    row = conn.execute("SELECT * FROM plan WHERE id=?", (plan_id,)).fetchone()
    _need(row is not None, "找不到识别计划")
    return row


def _jobs(conn, plan_id):
    return conn.execute("""SELECT job.id AS job_id, job.path, start, end, file_id, sha, lines FROM job
        JOIN source USING(plan_id,path) WHERE plan_id=? ORDER BY path,start""", (plan_id,)).fetchall()


def _sources(conn, plan_id):
    return {row["path"]: row["sha"] for row in conn.execute("SELECT * FROM source WHERE plan_id=?", (plan_id,))}


def _results(conn, plan_id, job_id=None):
    sources = _sources(conn, plan_id)
    params = (plan_id,) if job_id is None else (plan_id, job_id)
    extra = "" if job_id is None else " AND job.id=?"
    rows = conn.execute("""SELECT result.* FROM result JOIN job ON result.job_id=job.id
        JOIN plan AS origin ON origin.id=result.plan_id JOIN plan AS current ON current.id=job.plan_id
        WHERE job.plan_id=? AND origin.rowid<=current.rowid AND (origin.full OR origin.id=current.id)
        """ + extra + " ORDER BY origin.rowid DESC,result.seq DESC", params)
    latest = {}
    stale = set()
    for row in rows:
        jid = row["job_id"]
        if jid not in latest and jid not in stale:
            if all(sources.get(ref["path"]) == ref["sha"] for ref in json.loads(row["inputs"])):
                latest[jid] = row
            else:
                stale.add(jid)
    return latest, stale


def coverage(memory_db, plan_id) -> dict:
    with _memory(memory_db) as conn:
        p = _plan(conn, plan_id)
        results, _ = _results(conn, plan_id)
        jobs = [{"job_id": j["job_id"], "path": j["path"], "start": j["start"], "end": j["end"],
                 "status": "complete" if j["job_id"] in results else "pending"} for j in _jobs(conn, plan_id)]
        return {"plan_id": plan_id, "scope": "full" if p["full"] else "subset", "jobs": jobs,
                "complete": len(results), "pending": len(jobs) - len(results),
                "lines": sum(j["end"] - j["start"] + 1 for j in jobs),
                "excluded": json.loads(p["excluded"])}


def _input(conn, job, *, halo):
    start, end = job["start"], job["end"]
    a = max(1, start - HALO) if halo else start
    b = min(job["lines"], end + HALO) if halo else end
    raw_bytes, = conn.execute("SELECT raw_bytes FROM source_file WHERE file_id=? AND sha256=?",
                              (job["file_id"], job["sha"])).fetchone() or (None,)
    _need(raw_bytes is not None and hashlib.sha256(raw_bytes).hexdigest() == job["sha"], "原文字节不符")
    positions = list(raw._line_spans(raw_bytes))
    _need(len(positions) == job["lines"], "物理行数不符")
    rows = []
    found = conn.execute("""SELECT line_number,byte_start,byte_end,raw_name FROM source_line
        LEFT JOIN display_name_occurrence USING(file_id,line_number)
        WHERE file_id=? AND line_number BETWEEN ? AND ? ORDER BY line_number""", (job["file_id"], a, b))
    for expected, (n, l, r, name) in zip(range(a, b + 1), found, strict=True):
        _need(n == expected and positions[n - 1] == (n, l, r), "原文行地址不符")
        data = raw_bytes[l:r]
        _need(name == raw._display_name(data), "原文署名不符")
        rows.append({"line": n, "text": data.decode(), "raw_name": name})
    return {k: job[k] for k in ("job_id", "file_id", "path", "sha", "start", "end")} | {"rows": rows}


def _request(source, memory, plan_id, job_id, context_jobs, previous):
    p = _plan(memory, plan_id)
    identifiers = [job_id, *context_jobs]
    _need(len(identifiers) == len(set(identifiers)), "输入任务重复")
    jobs = {}
    for jid in identifiers:
        row = memory.execute("""SELECT job.id AS job_id, job.path, start, end, file_id, sha, lines
            FROM job JOIN source USING(plan_id,path) WHERE plan_id=? AND job.id=?""", (plan_id, jid)).fetchone()
        _need(row is not None, "输入任务不在计划中")
        jobs[jid] = row
    doc = {"plan_id": plan_id, "job_id": job_id, "processor": p["processor"], "previous_result_id": previous,
           "inputs": [_input(source, jobs[jid], halo=i == 0) for i, jid in enumerate(identifiers)]}
    return doc | {"request_id": _id("request", doc)}


def request(raw_db, memory_db, plan_id, job_id, *, context_jobs=()) -> dict:
    with _source(raw_db) as src, _memory(memory_db) as mem:
        selected, _ = _results(mem, plan_id, job_id)
        last = selected.get(job_id)
        return _request(src, mem, plan_id, job_id, context_jobs, last["id"] if last else None)


def refresh_context(memory_db, plan_id, job_id) -> list[str]:
    """Locate former cross-file inputs in the current plan for a pending rerun."""
    with _memory(memory_db) as conn:
        _plan(conn, plan_id)
        prior = conn.execute("""SELECT result.inputs FROM result JOIN plan origin ON origin.id=result.plan_id
            JOIN plan current ON current.id=? WHERE job_id=? AND origin.rowid<=current.rowid
            AND (origin.full OR origin.id=current.id) ORDER BY origin.rowid DESC,result.seq DESC LIMIT 1""",
                             (plan_id, job_id)).fetchone()
        if prior is None:
            return []
        choices = list(_jobs(conn, plan_id))
        selected = dict.fromkeys(j["job_id"] for ref in json.loads(prior["inputs"])[1:]
                                 for j in choices if j["path"] == ref["path"] and
                                 j["start"] <= ref["end"] and ref["start"] <= j["end"])
        selected.pop(job_id, None)
        return list(selected)


def _validate_result(doc, result):
    _need(isinstance(result, dict) and set(result) == {"run", "mentions"} and
          isinstance(result["run"], str) and bool(result["run"].strip()) and isinstance(result["mentions"], list),
          "模型结果应包含运行标识和人物出现列表")
    refs = {i["job_id"]: {r["line"] for r in i["rows"]} for i in doc["inputs"]}
    target = doc["inputs"][0]
    required = {r["line"] for r in target["rows"] if r["raw_name"] is not None and
                target["start"] <= r["line"] <= target["end"]}
    speakers = set()
    for mention in result["mentions"]:
        _need(isinstance(mention, dict) and set(mention) == {"line", "role", "person_id", "evidence"}, "人物字段错误")
        line = mention["line"]
        _need(type(line) is int and target["start"] <= line <= target["end"], "人物出现超出目标范围")
        role = mention["role"]
        _need(role in ("speaker", "mentioned", "narrated"), "人物角色类型错误")
        if role == "speaker":
            _need(line not in speakers, "发言重复")
            speakers.add(line)
        person = mention["person_id"]
        _need(person is None or isinstance(person, str) and bool(person.strip()), "人物标识错误")
        evidence = mention["evidence"]
        _need(isinstance(evidence, list) and bool(evidence), "每条判断需要引用原文")
        for e in evidence:
            _need(isinstance(e, dict) and set(e) == {"job_id", "line"} and isinstance(e["job_id"], str)
                  and type(e["line"]) is int and e["line"] in refs.get(e["job_id"], ()), "引用不在模型输入中")
        _need({"job_id": doc["job_id"], "line": line} in evidence, "缺少人物出现所在行")
    _need(required <= speakers, "模型输出遗漏有署名的发言")


def record(raw_db, memory_db, request_document, result) -> dict:
    """Verify the exact input and append a response atomically."""
    doc = request_document
    pid, jid = doc["plan_id"], doc["job_id"]
    with _source(raw_db) as src, _memory(memory_db, write=True) as mem:
        contexts = [i["job_id"] for i in doc["inputs"][1:]]
        _need(doc == _request(src, mem, pid, jid, contexts, doc["previous_result_id"]), "模型输入与原文不符")
        _validate_result(doc, result)
        payload = _json(result)
        replay = mem.execute("SELECT id,payload FROM result WHERE request_id=?", (doc["request_id"],)).fetchone()
        if replay:
            _need(replay["payload"] == payload, "同一请求已有不同结果")
            return {"result_id": replay["id"]}
        selected, _ = _results(mem, pid, jid)
        last = selected.get(jid)
        previous = last["id"] if last else None
        _need(doc["previous_result_id"] == previous, "结果已变化，请重新导出请求")
        rid = _id("result", [doc["request_id"], result])
        inputs = [{k: v for k, v in i.items() if k != "rows"} |
                  {"read_start": i["rows"][0]["line"], "read_end": i["rows"][-1]["line"]} for i in doc["inputs"]]
        mem.execute("INSERT INTO result(id,plan_id,job_id,request_id,inputs,previous,payload) VALUES(?,?,?,?,?,?,?)",
                    (rid, pid, jid, doc["request_id"], _json(inputs), previous, payload))
    return {"result_id": rid}


def history(memory_db, plan_id, job_id) -> dict:
    with _memory(memory_db) as conn:
        _plan(conn, plan_id)
        _need(conn.execute("SELECT 1 FROM job WHERE plan_id=? AND id=?", (plan_id, job_id)).fetchone(), "任务不在计划中")
        selected, _ = _results(conn, plan_id, job_id)
        latest = selected.get(job_id)
        rows = conn.execute("SELECT * FROM result WHERE job_id=? ORDER BY seq", (job_id,))
        results = [dict(r) | {"payload": json.loads(r["payload"]), "inputs": json.loads(r["inputs"])} for r in rows]
        return {"current": latest["id"] if latest else None, "results": results}


def lookup(memory_db, plan_id, person_id=None) -> list[dict]:
    """Return current model observations for an identity, or unresolved observations."""
    with _memory(memory_db) as conn:
        _plan(conn, plan_id)
        current, _ = _results(conn, plan_id)
        return [{"job_id": item["job_id"], "result_id": item["id"], "mention": mention,
                 "inputs": json.loads(item["inputs"])} for item in current.values()
                for mention in json.loads(item["payload"])["mentions"] if mention["person_id"] == person_id]


def delta(memory_db, old_plan_id, new_plan_id) -> dict:
    with _memory(memory_db) as conn:
        old_plan, new_plan = _plan(conn, old_plan_id), _plan(conn, new_plan_id)
        _need(old_plan["repo"] == new_plan["repo"], "仅比较同一原文仓库")
        _need(old_plan["full"] == new_plan["full"], "不能混同比较全量与样本范围")
        old, new = _sources(conn, old_plan_id), _sources(conn, new_plan_id)
        added = sorted(new.keys() - old.keys())
        removed = sorted(old.keys() - new.keys())
        changed = sorted(p for p in old.keys() & new.keys() if old[p] != new[p])
        old_results, _ = _results(conn, old_plan_id)
        results, _ = _results(conn, new_plan_id)
        new_jobs = {j["job_id"] for j in _jobs(conn, new_plan_id)}
        affected = sorted(jid for jid in old_results.keys() & new_jobs if jid not in results and any(
            new.get(ref["path"]) != ref["sha"] for ref in json.loads(old_results[jid]["inputs"])))
        unresolved = sorted(jid for jid, item in results.items() if (added or changed) and any(
            m["person_id"] is None for m in json.loads(item["payload"])["mentions"]))
        return {"added": added, "changed": changed, "removed": removed, "affected": affected,
                "unresolved": unresolved}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-db", default="data/records/raw.sqlite3")
    parser.add_argument("--memory-db", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("plan")
    p.add_argument("snapshot")
    p.add_argument("--processor", required=True)
    p.add_argument("--path", action="append")
    commands.add_parser("coverage").add_argument("plan")
    p = commands.add_parser("lookup")
    p.add_argument("plan")
    p.add_argument("--person-id")
    for cmd in ("request", "history"):
        p = commands.add_parser(cmd)
        p.add_argument("plan")
        p.add_argument("job")
        if cmd == "request":
            p.add_argument("--context-job", action="append", default=[])
    p = commands.add_parser("record")
    p.add_argument("request", type=Path)
    p.add_argument("result", type=Path)
    p = commands.add_parser("delta")
    p.add_argument("old")
    p.add_argument("new")
    p = commands.add_parser("run")
    p.add_argument("plan")
    p.add_argument("--limit", type=int)
    p.add_argument("--job", action="append", help="explicit rerun list, including completed jobs")
    p.add_argument("--context-job", action="append", default=[])
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("runner", nargs="+", help="JSON stdin/stdout executable; add runner options using a wrapper")
    args = parser.parse_args(argv)
    db, mem = args.raw_db, args.memory_db
    try:
        match args.command:
            case "plan": output = plan(db, mem, args.snapshot, processor=args.processor, paths=args.path)
            case "coverage": output = coverage(mem, args.plan)
            case "lookup": output = lookup(mem, args.plan, args.person_id)
            case "request": output = request(db, mem, args.plan, args.job, context_jobs=args.context_job)
            case "record": output = record(db, mem, json.loads(args.request.read_text()), json.loads(args.result.read_text()))
            case "history": output = history(mem, args.plan, args.job)
            case "delta": output = delta(mem, args.old, args.new)
            case "run":
                _need(args.limit is None or args.limit > 0, "limit 必须大于零")
                jobs = args.job or [j["job_id"] for j in coverage(mem, args.plan)["jobs"] if j["status"] == "pending"]
                for job_id in jobs[:args.limit]:
                    contexts = list(dict.fromkeys(refresh_context(mem, args.plan, job_id) + args.context_job))
                    doc = request(db, mem, args.plan, job_id, context_jobs=contexts)
                    reply = subprocess.run(args.runner, input=_json(doc), stdout=subprocess.PIPE,
                                           text=True, encoding="utf-8", check=True, timeout=args.timeout)
                    record(db, mem, doc, json.loads(reply.stdout))
                output = {k: v for k, v in coverage(mem, args.plan).items() if k != "jobs"}
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
