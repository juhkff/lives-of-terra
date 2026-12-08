"""Build and review a manually researched biography sample."""
from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote

from . import person_mapping as mapping


def build(db: Path, ledger: Path, people: dict, draft: dict) -> dict:
    report = mapping.build(db, ledger, people)
    person_id = draft['person_id']
    person = next((row for row in report['people'] if row['person_id'] == person_id), None)
    if person is None:
        raise ValueError('样稿人物不在归属样本中')
    locations = {(row['target']['source']['file_id'], row['target']['source']['line_start']): row
                 for row in report['mentions']}
    sentences = []
    seen = set()
    with mapping._source_db(db) as connection:
        connection.execute('BEGIN')
        source = mapping._Evidence(connection, report['snapshot_id'])
        for row in draft['sentences']:
            sentence_id = row['sentence_id']
            if not row['text'].strip() or not row['claim'].strip() or not sentence_id or sentence_id in seen:
                raise ValueError('句子、断言和句子编号须有效且编号不得重复')
            seen.add(sentence_id)
            refs = source.list(row['evidence'])
            for ref in refs:
                if 'pointer' in ref:
                    line = connection.execute(
                        'SELECT line_number FROM source_line WHERE file_id=? AND byte_start<=? AND byte_end>?',
                        (ref['file_id'], ref['byte_start'], ref['byte_start']),
                    ).fetchone()
                    if line:
                        ref['source_line'] = line[0]
            kind = row['kind']
            if kind not in {'档案记载', '剧情对白', '人物自述'}:
                raise ValueError('未知的证据性质')
            dependencies = []
            for address in row.get('mentions', []):
                file_id, line = address['file_id'], address['line']
                if not any(ref['file_id'] == file_id and 'line_start' in ref
                           and ref['line_start'] <= line <= ref['line_end'] for ref in refs):
                    raise ValueError('人物依赖须位于该句直接证据内')
                mention = locations.get((file_id, line))
                if mention is None or mention['person_id'] != person_id:
                    raise ValueError('该句依赖的人物归属待复查')
                dependencies.append({**address, 'target_id': mention['target']['target_id'],
                                     'revision': mention['revision']})
            if kind == '人物自述' and not dependencies:
                raise ValueError('人物自述须关联说话人归属')
            sentences.append({**row, 'assertion_id': 'assertion_' + sentence_id,
                              'evidence': refs, 'mentions': dependencies})
    if not 3 <= len(sentences) <= 5:
        raise ValueError('短传应包含三到五句')
    return {'version': 'biography-sample-v1', 'snapshot_id': report['snapshot_id'],
            'source_commit': report['source_commit'], 'person_id': person_id,
            'label': person['label'], 'sentences': sentences}


def review(db: Path, ledger: Path, people: dict, prior: dict) -> dict:
    report = mapping.build(db, ledger, people)
    current = {row['target']['target_id']: row for row in report['mentions']}
    same_source = (prior['snapshot_id'], prior['source_commit']) == (report['snapshot_id'], report['source_commit'])
    sentences = []
    for row in prior['sentences']:
        changed = [ref['target_id'] for ref in row['mentions']
                   if (mention := current.get(ref['target_id'])) is None
                   or mention['revision'] != ref['revision'] or mention['person_id'] != prior['person_id']]
        sentences.append({'sentence_id': row['sentence_id'], 'status': 'needs_review' if changed or not same_source else 'current',
                          'changed_mentions': changed})
    return {'same_source': same_source, 'sentences': sentences}


_STYLE = """<style>
:root {
  color-scheme: dark;
  --surface: #11171d;
  --line: #29333d;
  --accent: #81d1d8;
  --muted: #909eac;
  --review: #eda59a;
  background: #0a0d12;
  color: #cbd4de;
  font: 1rem/1.6 system-ui, "Noto Sans SC", "Microsoft YaHei", sans-serif;
}
* { box-sizing: border-box; }
body { margin: 0; }
main { max-width: 54rem; margin: 0 auto; padding: 2rem 1.5rem 3rem; }
h1 { margin: 0; padding-bottom: 1rem; border-bottom: 1px solid var(--line); color: #e6edf3; font-size: 1.3rem; }
.sentence { border-bottom: 1px solid #202a33; border-left: 2px solid transparent; }
.sentence[open] { background: var(--surface); border-left-color: var(--accent); }
.sentence.needs-review { border-left-color: #c47f75; }
summary { display: flex; align-items: start; gap: .8rem; padding: .8rem .85rem; cursor: pointer; list-style: none; }
summary::-webkit-details-marker { display: none; }
summary:hover { background: #111920; }
summary:focus-visible, a:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.sentence[open] > summary { border-bottom: 1px solid var(--line); }
.sentence-text { flex: 1; min-width: 0; overflow-wrap: anywhere; line-height: 1.85; }
.review-badge { flex: none; padding-top: .3rem; color: var(--review); font-size: .75rem; }
.disclosure-icon { flex: none; padding-top: .15rem; color: var(--muted); }
.sentence[open] .disclosure-icon { transform: rotate(90deg); color: var(--accent); }
.evidence { padding: .85rem 1rem 1rem; font-size: .85rem; overflow-wrap: anywhere; }
.evidence h2 { margin: 0; color: var(--accent); font-size: .85rem; font-weight: 600; }
.evidence ul { margin: .65rem 0 0; padding-left: 1.2rem; }
.evidence li + li { margin-top: .5rem; }
.evidence a { color: var(--accent); }
.evidence code { display: block; color: var(--muted); font-size: .9em; }
@media (max-width: 760px) {
  main { padding: 1.2rem .8rem 2rem; }
  summary { gap: .45rem; padding: .7rem .6rem; }
}
</style>"""


def render(report: dict, status: dict | None = None) -> str:
    parts = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             f'<title>{escape(report["label"])}短传</title>',
             _STYLE, '</head><body>', f'<main><h1>{escape(report["label"])}短传</h1>']
    root = 'https://github.com/Kengxxiao/ArknightsGameData/blob/' + report['source_commit'] + '/'
    pending = {row['sentence_id'] for row in status['sentences'] if row['status'] == 'needs_review'} if status else set()
    for row in report['sentences']:
        needs_review = row['sentence_id'] in pending
        row_class = 'sentence needs-review' if needs_review else 'sentence'
        marker = '<strong class="review-badge">需要复查</strong>' if needs_review else ''
        parts.extend([
            f'<details class="{row_class}">',
            f'<summary><span class="sentence-text">{escape(row["text"])}</span>{marker}'
            '<span class="disclosure-icon" aria-hidden="true">›</span></summary>',
            f'<section class="evidence"><h2>出处 · {escape(row["kind"])}</h2><ul>',
        ])
        for ref in row['evidence']:
            location = root + quote(ref['path'])
            if 'pointer' in ref:
                if 'source_line' in ref:
                    location += f'#L{ref["source_line"]}'
                description = f'JSON Pointer {ref["pointer"]}，字节 {ref["byte_start"]}–{ref["byte_end"]}'
            else:
                start, end = ref['line_start'], ref['line_end']
                location += f'#L{start}-L{end}' if end != start else f'#L{start}'
                description = f'原文第 {start}–{end} 行' if end != start else f'原文第 {start} 行'
            parts.append(f'<li><a href="{escape(location, quote=True)}">{escape(ref["path"])}</a> '
                         f'<code>{escape(description)}</code></li>')
        parts.append('</ul></section></details>')
    return '\n'.join([*parts, '</main></body></html>', ''])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('db', 'ledger', 'people', 'draft'):
        parser.add_argument('--' + key, type=Path, required=True)
    parser.add_argument('--review', action='store_true', help='检查 --draft 指定的已生成报告')
    parser.add_argument('--html', action='store_true')
    args = parser.parse_args(argv)
    try:
        people = json.loads(args.people.read_bytes())
        draft = json.loads(args.draft.read_bytes())
        people = people.get('manifest', people)
        if args.review:
            status = review(args.db, args.ledger, people, draft)
            result = render(draft, status) if args.html else json.dumps(status, ensure_ascii=False, indent=2)
        else:
            report = build(args.db, args.ledger, people, draft)
            result = render(report) if args.html else json.dumps(report, ensure_ascii=False, indent=2)
        print(result)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
