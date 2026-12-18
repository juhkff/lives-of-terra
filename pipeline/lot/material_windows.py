"""Read-only literal search for the cross-scene material trial."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .raw import _check_database, _identity, _line_spans
from .source import BASELINE

# Ordered path and SHA-256 pairs for the 28 files of this fixed sample.
INVENTORY = 'f3a74c5df3e80bd7a3d5852b017836850096474fc30e3da2057d2f1a84ee3f61'


def windows(lines, term, radius, follow=None):
    """Expand physical lines in one file. Follow-up hits require a primary hit."""
    if not term.strip() or type(radius) is not int or radius < 0 or (follow is not None and not follow.strip()):
        raise ValueError('查找词不能为空，半径不能为负')
    hits = [i for i, text in enumerate(lines, 1) if term in text]
    if not hits:
        return []
    extra = [i for i, text in enumerate(lines, 1) if follow and follow in text]
    ranges = []
    for i in sorted(set(hits + extra)):
        start, end = max(1, i - radius), min(len(lines), i + radius)
        if ranges and start <= ranges[-1][1] + 1:
            ranges[-1][1] = end
        else:
            ranges.append([start, end])
    return [dict(start=a, end=b, hits=[i for i in hits if a <= i <= b],
                 follow_hits=[i for i in extra if a <= i <= b],
                 source='\n'.join(f'{i} {lines[i-1].strip()}' for i in range(a, b + 1)))
            for a, b in ranges]


def nearby(spans, radius):
    """A match anywhere in the same file is insufficient for this comparison."""
    return any(abs(a - b) <= radius for span in spans
               for a in span['hits'] for b in span['follow_hits'])


def chapter_files(db):
    """Read and verify the fixed chapter-10 trial scope in one transaction."""
    files = []
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('BEGIN')
        _check_database(conn)
        rows = conn.execute('''SELECT snapshot_id, file_id, path, sha256, line_count, raw_bytes
            FROM source_file JOIN snapshot USING(snapshot_id)
            WHERE repo=? AND source_commit=? AND (path GLOB ? OR path GLOB ?)
            ORDER BY path''', (BASELINE.repo, BASELINE.commit,
                               'zh_CN/gamedata/story/obt/main/level_main_10-*.txt',
                               'zh_CN/gamedata/story/obt/main/level_st_10-*.txt'))
        for snapshot, fid, path, digest, count, raw in rows:
            spans = _line_spans(raw)
            if (sha256(raw).hexdigest() != digest or len(spans) != count
                    or fid != _identity('file', snapshot, path, digest)):
                raise ValueError(f'原文版本或行数不符 {path}')
            stored = conn.execute('''SELECT line_number, byte_start, byte_end FROM source_line
                                     WHERE file_id=? ORDER BY line_number''', (fid,))
            if list(stored) != spans:
                raise ValueError(f'原文行地址不符 {path}')
            lines = [raw[a:b].decode('utf-8') for _, a, b in spans]
            files.append(dict(file_id=fid, path=path, sha256=digest, line_count=count, lines=lines))
    inventory = ''.join(f"{f['path']} {f['sha256']}\n" for f in files)
    if sha256(inventory.encode()).hexdigest() != INVENTORY:
        raise ValueError('固定第十章样本的 28 个文件清单不符')
    return files


def search(db, term, radius=25, follow=None, near_only=False):
    """Scan the fixed chapter-10 trial scope, keeping file-local line numbers."""
    if near_only and not follow:
        raise ValueError('近邻筛选需要补查词')
    files = chapter_files(db)
    for file in files:
        spans = windows(file.pop('lines'), term, radius, follow)
        file['windows'] = [] if near_only and not nearby(spans, radius) else spans
    return dict(source_commit=BASELINE.commit, term=term, radius=radius, follow=follow,
                near_only=near_only, files=files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='主线第十章字面检索试验，输出候选原文片段')
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--term', required=True)
    parser.add_argument('--radius', type=int, default=25)
    parser.add_argument('--follow')
    parser.add_argument('--near-only', action='store_true',
                        help='仅保留两词曾在半径内共现的文件的全部候选片段')
    print(json.dumps(search(**vars(parser.parse_args())), ensure_ascii=False))
