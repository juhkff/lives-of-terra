"""Find named dialogue to review in one complete chapter-10 story file."""

import argparse
import json
from pathlib import Path
import sqlite3

from .material_windows import chapter_files
from .raw import _display_name
from .source import BASELINE


def discover(lines, names, radius=4):
    """Use dialogue distance for candidates, retaining physical source numbers."""
    if type(radius) is not int or radius < 0:
        raise ValueError('对白半径须为非负整数')
    if (not isinstance(names, list) or not names
            or not all(isinstance(s, str) and s and s == s.strip() for s in names)
            or len(names) != len(set(names))):
        raise ValueError('请提供非空且不重复的称呼')
    dialogue = []
    hits = {}
    for n, line in enumerate(lines, 1):
        label = _display_name(line.encode())
        if not label:
            continue
        dialogue.append(n)
        # Literal hits propose work only. Keep original names even for doubtful identities.
        found = [name for name in names if name in line]
        if found:
            hits[n] = found
    targets = set()
    for i, n in enumerate(dialogue):
        if n in hits:
            targets.update(dialogue[max(0, i - radius):i + radius + 1])
    return dict(dialogue_count=len(dialogue), hits=[dict(line=n, terms=t) for n, t in hits.items()],
                targets=sorted(targets))


def prepare(db, stage, names, radius=4):
    path = f'zh_CN/gamedata/story/obt/main/level_main_10-{stage}.txt'
    file = next((f for f in chapter_files(db) if f['path'] == path), None)
    if file is None:
        raise ValueError('未知第十章关卡文件')
    lines = file['lines']
    report = discover(lines, names, radius)
    payload = None
    if report['targets']:
        person = names[0] if len(names) == 1 else f'{names[0]}（{"、".join(names[1:])}）'
        source = '\n'.join(f'{n} {s.strip()}' for n, s in enumerate(lines, 1))
        payload = dict(person=person, targets=report['targets'], source=source)
    return dict(source_commit=BASELINE.commit, file_id=file['file_id'], path=path,
                sha256=file['sha256'], line_count=len(lines), names=names, radius=radius,
                payload=payload, **report)


def main():
    parser = argparse.ArgumentParser(description='主线第十章角色核查候选，只读原文')
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--stage', required=True, help='例如 01_beg')
    parser.add_argument('--name', dest='names', action='append', required=True, help='本场已核称呼，可重复指定')
    parser.add_argument('--radius', type=int, default=4, help='前后各取多少条署名对白')
    parser.add_argument('--payload', action='store_true', help='仅输出 roles 输入，无候选时报错')
    args = parser.parse_args()
    try:
        report = prepare(args.db, args.stage, args.names, args.radius)
        if args.payload and not report['targets']:
            parser.error('无待核行，请检查称呼和范围')
        print(json.dumps(report['payload'] if args.payload else report, ensure_ascii=False))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
