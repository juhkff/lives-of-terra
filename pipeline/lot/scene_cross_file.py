"""Rank candidate context jobs from other files in a scene-memory plan."""

import argparse
from collections import Counter
import json
import math
import sqlite3
import sys

from . import scene_memory as memory
from .scene_context import _DIALOGUE, _WORDS

FOCUS_RADIUS = 8
NEIGHBOR_WEIGHT = 0.25


def _terms(row):
    text = row["text"].strip()
    if text.startswith("["):
        dialogue = _DIALOGUE.match(text) if row["raw_name"] is not None else None
        if dialogue is None:
            return set()
        text = dialogue[1]
    terms = set()
    for word in _WORDS.findall(text.lower()):
        if word.isascii():
            terms.add(word)
        else:
            for width in range(2, 6):
                terms.update(word[i:i + width] for i in range(len(word) - width + 1))
    return terms


def rank(raw_db, memory_db, plan_id, job_id, *, lines=None, limit=5):
    """Score the strongest matching line in each other-file job using lexical overlap."""
    memory._need(type(limit) is int and limit >= 0, "候选数量必须为非负整数")
    focus = tuple(lines) if lines is not None else ()
    with memory._source(raw_db) as source, memory._memory(memory_db) as ledger:
        target = memory._request(source, ledger, plan_id, job_id, (), None)["inputs"][0]
        memory._need(all(type(n) is int and target["start"] <= n <= target["end"] for n in focus),
                     "待复核行不在目标任务中")
        if limit == 0:
            return []
        focus = set(focus)
        if focus:
            query_rows = [row for row in target["rows"]
                          if any(abs(row["line"] - n) <= FOCUS_RADIUS for n in focus)]
        else:
            query_rows = [row for row in target["rows"]
                          if target["start"] <= row["line"] <= target["end"]]
        query = {}
        for row in query_rows:
            weight = NEIGHBOR_WEIGHT if focus and row["line"] not in focus else 1.0
            for term in _terms(row):
                query[term] = max(query.get(term, 0.0), weight)
        if not query:
            return []

        candidates = [job for job in memory._jobs(ledger, plan_id) if job["path"] != target["path"]]
        matches = []
        frequency = Counter()
        for job in candidates:
            original = memory._input(source, job, halo=False)
            matching_lines = []
            for row in original["rows"]:
                overlap = _terms(row) & query.keys()
                if overlap:
                    matching_lines.append((row["line"], overlap))
            if matching_lines:
                frequency.update(set().union(*(overlap for _, overlap in matching_lines)))
                matches.append((job, matching_lines))

    # Longer shared Chinese phrases and terms found in fewer jobs carry more weight.
    weights = {term: query[term] * (1 if term.isascii() else len(term) - 1)
               * math.log1p(len(candidates) / count) for term, count in frequency.items()}
    ranked = []
    for job, matching_lines in matches:
        best_score, best_line, shared_terms = max(
            (math.fsum(weights[term] for term in sorted(overlap)), -line, len(overlap))
            for line, overlap in matching_lines
        )
        ranked.append({key: job[key] for key in ("job_id", "path", "file_id", "sha", "start", "end")}
                      | {"score": round(best_score, 8), "best_line": -best_line, "shared_terms": shared_terms})
    ranked.sort(key=lambda item: (-item["score"], item["path"], item["start"]))
    return ranked[:limit]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-db", default="data/records/raw.sqlite3")
    parser.add_argument("--memory-db", required=True)
    parser.add_argument("plan")
    parser.add_argument("job")
    parser.add_argument("--line", type=int, action="append",
                        help="target line to focus on (repeatable, searches ±8 physical lines)")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        output = rank(args.raw_db, args.memory_db, args.plan, args.job, lines=args.line, limit=args.limit)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
