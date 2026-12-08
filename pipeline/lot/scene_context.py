"""Rank nearby same-file scene jobs as optional context for identity review."""

import argparse
from collections import Counter
import json
import math
import re
import sqlite3
import sys

from . import scene_memory as memory

_DIALOGUE = re.compile(r"^\s*\[name\b[^\]\r\n]*\](.*)$", re.IGNORECASE)
_WORDS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+", re.IGNORECASE)


def _features(rows):
    terms = set()
    for row in rows:
        text = row["text"].strip()
        if text.startswith("["):
            match = _DIALOGUE.match(text) if row["raw_name"] is not None else None
            if not match:
                continue
            text = match[1]
        for word in _WORDS.findall(text.lower()):
            if word.isascii():
                terms.add(word)
            else:
                for width in (2, 3):
                    terms.update(word[i:i + width] for i in range(len(word) - width + 1))
    return terms


def rank(raw_db, memory_db, plan_id, job_id, *, lines=None, limit=2, radius=4):
    """Return deterministic candidates and source ranges, never a person ID."""
    memory._need(type(limit) is int and limit >= 0 and type(radius) is int and radius >= 1,
                 "候选数量必须非负，检索半径必须为正整数")
    with memory._source(raw_db) as source, memory._memory(memory_db) as ledger:
        target = memory._request(source, ledger, plan_id, job_id, (), None)["inputs"][0]
        focus = sorted(set(lines or ()))
        memory._need(all(type(n) is int and target["start"] <= n <= target["end"] for n in focus),
                     "待复核行不在目标任务中")
        if focus:
            query_rows = [r for r in target["rows"] if any(abs(r["line"] - n) <= 8 for n in focus)]
        else:
            query_rows = target["rows"]
        query = _features(query_rows)
        visible = {row["line"] for row in target["rows"]}
        neighbors = ledger.execute("""SELECT job.id AS job_id, job.path, start, end, file_id, sha, lines
            FROM job JOIN source USING(plan_id,path) WHERE plan_id=? AND job.path=? AND job.id<>?
            AND start BETWEEN ? AND ? ORDER BY start""", (plan_id, target["path"], job_id,
            target["start"] - radius * memory.WINDOW, target["start"] + radius * memory.WINDOW)).fetchall()
        candidates = []
        for neighbor in neighbors:
            original = memory._input(source, neighbor, halo=False)
            unread = [row for row in original["rows"] if row["line"] not in visible]
            if unread:
                candidates.append((neighbor, _features(unread)))
    frequency = Counter(term for _, terms in candidates for term in terms & query)
    ranked = []
    for neighbor, terms in candidates:
        overlap = terms & query
        weight = math.fsum(math.log1p(len(candidates) / frequency[term]) for term in sorted(overlap))
        distance = abs(neighbor["start"] - target["start"]) // memory.WINDOW
        score = weight / math.sqrt(max(1, len(terms)))
        ranked.append({"job_id": neighbor["job_id"], "start": neighbor["start"], "end": neighbor["end"],
                       "score": round(score, 8), "distance": distance, "shared_terms": len(overlap)})
    ranked.sort(key=lambda item: (-item["score"], item["distance"], item["start"]))
    return ranked[:limit]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-db", default="data/records/raw.sqlite3")
    parser.add_argument("--memory-db", required=True)
    parser.add_argument("plan")
    parser.add_argument("job")
    parser.add_argument("--line", type=int, action="append")
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--radius", type=int, default=4)
    args = parser.parse_args(argv)
    try:
        output = rank(args.raw_db, args.memory_db, args.plan, args.job, lines=args.line,
                      limit=args.limit, radius=args.radius)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
