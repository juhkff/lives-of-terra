"""Offline workspace inventory and portable material-trial prompts."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from string import Template
import sys

from .raw import _check_database, _display_name
from .source import BASELINE

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = Path('.agents/skills/terra-material-trial/prompts')
FIELDS = {
    'extract': {'cast', 'question', 'source'},
    'review': {'candidates', 'source'},
    'select': {'question', 'candidates'},
    'roles': {'person', 'targets', 'source'},
    'roles-v2': {'person', 'targets', 'source'},
}
TEMPLATES = {name: f'{name}-v1.txt' for name in FIELDS}
TEMPLATES['roles-v2'] = 'roles-v2.txt'
REQUIRED = (
    'AGENTS.md', 'README.md', 'docs/progress.md', 'docs/design.md', 'docs/development.md',
    'docs/workspace-recovery.md', '.agents/README.md', '.agents/presets.md',
    '.agents/workflows/session.md', '.agents/presets/material-trial.json',
    '.agents/skills/terra-biography-writing/SKILL.md',
    '.agents/skills/terra-biography-writing/biographer.md',
    '.agents/skills/terra-material-trial/SKILL.md',
    *(str(PROMPTS / filename) for filename in TEMPLATES.values()),
)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 字段或候选编号重复')
        result[key] = value
    return result


def candidates_json(rows):
    if not isinstance(rows, dict) or not rows:
        raise ValueError('candidates 应为非空对象')
    previous = 0
    for key, row in rows.items():
        if not (key.isascii() and key.isdecimal() and not key.startswith('0')
                and int(key) > previous):
            raise ValueError('候选编号应为严格递增的正整数')
        previous = int(key)
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError('候选应只含前四列')
        lines, actors, uncertain, text = row
        if not (isinstance(lines, list) and lines and all(type(i) is int and i > 0 for i in lines)
                and isinstance(actors, list) and isinstance(uncertain, list)
                and all(isinstance(s, str) and s.strip() for s in [*actors, *uncertain, text])):
            raise ValueError('请核对行号、姓名数组和候选陈述')
    return json.dumps(rows, ensure_ascii=False)


def _role_lines(source, targets):
    if not (isinstance(targets, list) and targets and all(type(n) is int and n > 0 for n in targets)
            and targets == sorted(set(targets)) and isinstance(source, str)):
        raise ValueError('待核行号须为严格递增的正整数数组')
    names = {}
    previous = 0
    for line in source.split('\n'):
        key, sep, body = line.partition(' ')
        if not (sep and key.isascii() and key.isdecimal() and not key.startswith('0') and int(key) > previous):
            raise ValueError('原文须按行号递增且不可重复')
        previous = int(key)
        names[previous] = _display_name(body.encode())
    if not all(names.get(n) for n in targets):
        raise ValueError('待核行缺失或无原署名')
    return names


def validate_roles(payload, rows):
    """Check a response against the supplied excerpt, without inferring identity."""
    render('roles', payload)
    targets = payload['targets']
    names = _role_lines(payload['source'], targets)
    if not isinstance(rows, list) or len(rows) != len(targets):
        raise ValueError('每个待核行须有一条结果')
    for target, row in zip(targets, rows):
        if not isinstance(row, list) or len(row) != 6:
            raise ValueError('角色结果须有六列')
        n, name, listener, role, text, refs = row
        if type(n) is not int or n != target or names[n] != name:
            raise ValueError('行号或原署名不符')
        if (role not in ('发言者', '受话者', '被提及', '无关', '待核')
                or not all(isinstance(s, str) and s.strip() for s in (listener, text))):
            raise ValueError('角色、受话者或陈述无效')
        if not (isinstance(refs, list) and all(type(i) is int and i in names for i in refs)
                and n in refs and refs == sorted(set(refs))):
            raise ValueError('依据须有本行，按序去重且来自同一输入')


def render(name, payload):
    if name not in FIELDS or not isinstance(payload, dict) or set(payload) != FIELDS[name]:
        raise ValueError('模板或输入字段不匹配')
    fields = dict(payload)
    if name in ('roles', 'roles-v2'):
        _role_lines(fields['source'], fields['targets'])
        fields['targets'] = json.dumps(fields['targets'])
    if 'candidates' in fields:
        fields['candidates'] = candidates_json(fields['candidates'])
    if not all(isinstance(v, str) and v.strip() for v in fields.values()):
        raise ValueError('文本字段不能为空')
    template = (ROOT / PROMPTS / TEMPLATES[name]).read_text(encoding='utf-8')
    return Template(template.removesuffix('\n')).substitute(fields)


def snapshot_count(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        _check_database(db)
        return db.execute('SELECT count(*) FROM snapshot JOIN source_file USING(snapshot_id) '
                          'WHERE repo=? AND source_commit=?', (BASELINE.repo, BASELINE.commit)).fetchone()[0]


def check(root, require_raw=False):
    print('Python', sys.version.split()[0], 'SQLite', sqlite3.sqlite_version)
    git = shutil.which('git')
    print('Git', git or '未找到', 'Node（可选）', shutil.which('node') or '未找到')
    missing = [p for p in REQUIRED if not (root / p).is_file()]
    print('协作文件缺失', ', '.join(missing) or '无')
    for path in ('source/ArknightsGameData', 'source/fetch_meta.json', 'records/corrections.sqlite3',
                 'records/person-editor.sqlite3', 'records/scene-editor.sqlite3', 'derived'):
        print('存在' if (root / 'data' / path).exists() else '未找到', 'data/' + path)
    db = root / 'data/records/raw.sqlite3'
    count = 0
    if db.is_file():
        count = snapshot_count(db)
        print('固定提交', BASELINE.commit, '原文文件数', count, '（未做全量审计）')
    else:
        print('缺少原文库，可进行不依赖本地数据的工作')
    return bool(git and not missing and (count or not require_raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('check').add_argument('--require-raw', action='store_true')
    commands.add_parser('render').add_argument('template', choices=FIELDS)
    commands.add_parser('check-roles').add_argument('payload', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'check':
            return 0 if check(ROOT, args.require_raw) else 1
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8'), object_pairs_hook=unique_fields)
        if args.command == 'check-roles':
            original = json.loads(args.payload.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)
            validate_roles(original, payload)
            print(f'通过结构与署名检查 {len(payload)} 行，语义需回查原文')
            return 0
        sys.stdout.buffer.write(render(args.template, payload).encode('utf-8'))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    sys.exit(main())
