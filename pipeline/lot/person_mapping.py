"""Build an evidence-addressed sample of scoped person attributions."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

from . import corrections, raw

VERSION = "person-sample-v1"
UNRESOLVED = "unresolved"
PERSON_ID = re.compile(r"person_[0-9a-f]{32}")


class MappingError(ValueError):
    pass


def _require(condition, message: str) -> None:
    if not condition:
        raise MappingError(message)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _digest(value) -> str:
    return sha256(_json(value).encode()).hexdigest()


def _keys(value, *fields) -> None:
    _require(isinstance(value, dict) and set(value) == set(fields), f"字段须为 {', '.join(fields)}")


def _string(value, *, allow_empty: bool = False) -> bool:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def _interval(start, end) -> None:
    _require(type(start) is int and type(end) is int and 1 <= start <= end <= 2**53 - 1, "无效的原始行范围")


class _Evidence:
    def __init__(self, db: sqlite3.Connection, snapshot_id: str):
        self.db = db
        self.snapshot_id = snapshot_id
        self.files = {}

    def file(self, file_id: str) -> dict:
        _require(_string(file_id), "无效的 file_id")
        if file_id not in self.files:
            row = self.db.execute("SELECT path,sha256,line_count FROM source_file WHERE file_id=? AND snapshot_id=?",
                                  (file_id, self.snapshot_id)).fetchone()
            _require(row is not None, f"文件不在指定原文快照 {file_id}")
            path, digest, count = row
            self.files[file_id] = dict(file_id=file_id, path=path, file_sha256=digest, line_count=count)
        return self.files[file_id]

    def reference(self, ref: dict) -> dict:
        _require(isinstance(ref, dict), "证据须为定位对象")
        if "pointer" in ref:
            _keys(ref, "file_id", "pointer", "parser_version")
            _require(_string(ref['pointer'], allow_empty=True) and _string(ref['parser_version']), "无效的字段地址")
            file = self.file(ref['file_id'])
            row = self.db.execute("""SELECT j.byte_start,j.byte_end,
                substr(f.raw_bytes,j.byte_start+1,j.byte_end-j.byte_start)
                FROM json_field j JOIN source_file f USING(file_id)
                WHERE j.file_id=? AND j.pointer=? AND j.parser_version=?""",
                (ref['file_id'], ref['pointer'], ref['parser_version'])).fetchone()
        else:
            _keys(ref, "file_id", "line_start", "line_end")
            start, end = ref['line_start'], ref['line_end']
            _interval(start, end)
            file = self.file(ref['file_id'])
            row = self.db.execute("""SELECT a.byte_start,b.byte_end,
                substr(f.raw_bytes,a.byte_start+1,b.byte_end-a.byte_start)
                FROM source_line a JOIN source_line b USING(file_id) JOIN source_file f USING(file_id)
                WHERE a.file_id=? AND a.line_number=? AND b.line_number=?""",
                (ref['file_id'], start, end)).fetchone()
        _require(row is not None, "证据地址未索引或超出原文范围")
        begin, end, content = row
        return {**ref, 'path': file['path'], 'file_sha256': file['file_sha256'], 'byte_start': begin,
                'byte_end': end, 'sha256': sha256(content).hexdigest()}

    def list(self, refs) -> list[dict]:
        _require(isinstance(refs, list) and refs, "至少提供一条原文证据")
        resolved = [self.reference(ref) for ref in refs]
        _require(len({_json(ref) for ref in resolved}) == len(resolved), "证据地址重复")
        return sorted(resolved, key=_json)


def _source_db(db: str | Path):
    return closing(sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True))


def _records(source: _Evidence, sample: dict):
    people, rules = {}, defaultdict(list)
    for person in sample['people']:
        _keys(person, 'person_id', 'label', 'evidence')
        pid = person['person_id']
        _require(isinstance(pid, str) and PERSON_ID.fullmatch(pid) and pid not in people, "无效或重复的人物 ID")
        _require(_string(person['label']), "人物标签不能为空")
        people[pid] = {**person, 'evidence': source.list(person['evidence'])}
    _require(people, "样本须包含人物")
    alias_ids = set()
    for alias in sample['aliases']:
        _keys(alias, 'alias_id', 'file_id', 'start', 'end', 'name', 'person_id', 'evidence')
        alias_id, name, pid = alias['alias_id'], alias['name'], alias['person_id']
        _require(_string(alias_id) and alias_id not in alias_ids, "无效或重复的别名规则 ID")
        _require(_string(name) and name.strip().casefold() != 'char_empty', "无效的别名")
        _require(isinstance(pid, str) and pid in people, "别名引用未知人物")
        _interval(alias['start'], alias['end'])
        file = source.file(alias['file_id'])
        _require(file['path'].startswith(raw.STORY_PREFIX) and file['path'].endswith('.txt')
                 and Path(file['path']).name != 'avg_segment_report.txt' and alias['end'] <= file['line_count'],
                 "别名范围须落在剧情原文内")
        alias_ids.add(alias_id)
        evidence = source.list(alias['evidence'])
        _require(any(ref['file_id'] == alias['file_id'] and 'line_start' in ref
                     and ref['line_start'] <= alias['end'] and ref['line_end'] >= alias['start']
                     for ref in evidence), "别名须附覆盖范围内的剧情证据")
        rules[(alias['file_id'], name)].append({**alias, 'evidence': evidence})
    return people, rules


def _targets(source: _Evidence, sample: dict, people: dict, rules: dict, code: str) -> list[dict]:
    generic_names = sample['generic_names']
    _require(isinstance(generic_names, list) and all(_string(item) for item in generic_names)
             and len(set(generic_names)) == len(generic_names), "通用称呼须为无重复的非空字符串列表")
    targets = {}
    catalog = _digest(people)
    for spec in sample['mentions']:
        _keys(spec, 'file_id', 'line')
        file_id, line = spec['file_id'], spec['line']
        location = source.reference(dict(file_id=file_id, line_start=line, line_end=line))
        _require(location['path'].startswith(raw.STORY_PREFIX) and location['path'].endswith('.txt')
                 and Path(location['path']).name != 'avg_segment_report.txt', "出现位置须落在剧情原文内")
        row = source.db.execute("""SELECT d.raw_name, substr(f.raw_bytes,l.byte_start+1,l.byte_end-l.byte_start)
            FROM display_name_occurrence d JOIN source_line l USING(file_id,line_number)
            JOIN source_file f USING(file_id) WHERE d.file_id=? AND d.line_number=?""", (file_id, line)).fetchone()
        _require(row is not None and _string(row[0]) and raw._display_name(row[1]) == row[0],
                 f"该行没有与原文相符的显示名索引 {file_id} L{line}")
        name = row[0]
        placeholder = name.strip().casefold() == 'char_empty'
        applicable = sorted((a for a in rules.get((file_id, name), []) if a['start'] <= line <= a['end']),
                            key=lambda a: a['alias_id'])
        candidates = sorted({a['person_id'] for a in applicable})
        kind = candidates[0] if len(candidates) == 1 else UNRESOLVED
        reason = ('placeholder' if placeholder else 'scoped_alias' if len(candidates) == 1 else
                  'ambiguous' if candidates else 'generic' if name in generic_names else 'missing_evidence')
        target_id = 'mention_' + _digest([file_id, line])
        _require(target_id not in targets, "出现位置重复")
        automatic = {'kind': kind, 'text': name}
        target = {'target_id': target_id, 'scope_id': 'person_' + target_id, 'source': location,
                  'basis': {'processor_version': VERSION, 'code_sha256': code,
                            'value_sha256': _digest([automatic, applicable, reason, catalog])},
                  'automatic': automatic,
                  'editable': {'text': False, 'kind': [UNRESOLVED] if placeholder else [UNRESOLVED, *sorted(people)]}}
        targets[target_id] = dict(target=target, candidate_ids=candidates, alias_rules=applicable, reason=reason)
    _require(targets, "样本须包含出现位置")
    return sorted(targets.values(), key=lambda x: (x['target']['source']['path'], x['target']['source']['line_start']))


def _assemble(db: str | Path, ledger: str | Path, sample: dict):
    _keys(sample, 'snapshot_id', 'people', 'aliases', 'mentions', 'generic_names')
    _require(_string(sample['snapshot_id']) and all(isinstance(sample[k], list) for k in ('people', 'aliases', 'mentions')),
             "样本须给出快照和人物、别名、出现位置数组")
    code = sha256(Path(__file__).read_bytes()).hexdigest()
    with _source_db(db) as connection:
        connection.execute('BEGIN')
        raw._check_database(connection)
        snapshot = connection.execute('SELECT repo,source_commit FROM snapshot WHERE snapshot_id=?',
                                      (sample['snapshot_id'],)).fetchone()
        _require(snapshot is not None, "原文快照不存在")
        evidence = _Evidence(connection, sample['snapshot_id'])
        people, rules = _records(evidence, sample)
        entries = _targets(evidence, sample, people, rules, code)
        targets = [entry['target'] for entry in entries]
        resolved = corrections.resolve(ledger, targets)
        for entry in entries:
            target = entry['target']
            state = resolved['by_target'][target['target_id']]
            current = target['automatic']['kind']
            support = []
            if state['status'] == 'applied':
                try:
                    _keys(state['changes'], 'kind', 'note')
                    support = evidence.list(json.loads(state['changes']['note'], object_pairs_hook=corrections._unique_object))
                    current = state['changes']['kind']
                except (MappingError, ValueError, sqlite3.Error) as exc:
                    raise MappingError("已应用的人物更正缺少有效证据") from exc
            elif state['status'] in {'conflict', 'needs_review'}:
                current = UNRESOLVED
            entry.update(person_id=None if current == UNRESOLVED else current,
                         correction_status=state['status'], heads=state['heads'], history=state['history'],
                         correction_evidence=support, revision=_digest([target, state['heads']]))
    aliases = sorted((a for values in rules.values() for a in values), key=lambda a: a['alias_id'])
    report = {'version': VERSION, 'snapshot_id': sample['snapshot_id'], 'repo': snapshot[0], 'source_commit': snapshot[1],
              'people': [people[key] for key in sorted(people)], 'aliases': aliases, 'mentions': entries}
    report['report_id'] = 'person_report_' + _digest(report)
    return report, targets, resolved['scope_states']


def build(db: str | Path, ledger: str | Path, sample: dict) -> dict:
    """Render the current sample without writing to either database."""
    return _assemble(db, ledger, sample)[0]


def register(db: str | Path, ledger: str | Path, sample: dict) -> dict:
    """Register the exact generated report and its dependency set."""
    report, targets, tokens = _assemble(db, ledger, sample)
    metadata = {key: report[key] for key in ('snapshot_id', 'source_commit', 'people', 'aliases')}
    status = corrections.register_report(ledger, report['report_id'], targets, metadata={'kind': VERSION, **metadata},
                                         expected_scope_states=tokens)
    if status['status'] != 'current':
        raise corrections.StaleNodeError("此报告是历史版本，请使用当前样本")
    return report


def revise(db: str | Path, ledger: str | Path, sample: dict, target_id: str, *, revision: str,
           author: str, reason: str, action: str, person_id: str | None = None,
           evidence: list[dict] | None = None) -> dict:
    """Append a reviewed assignment, explicit unresolved state or withdrawal."""
    report = build(db, ledger, sample)
    entry = next((item for item in report['mentions'] if item['target']['target_id'] == target_id), None)
    _require(entry is not None, "当前样本没有该目标")
    if revision != entry['revision']:
        raise corrections.StaleNodeError("人物目标或校正记录已经变化")
    _require(action in ('replace', 'retract'), "无效的人物操作")
    changes = {}
    target = entry['target']
    if action == 'replace':
        if person_id is None:
            person_id = UNRESOLVED
        _require(person_id in target['editable']['kind'], "该位置不能指定此人物")
        with _source_db(db) as connection:
            connection.execute('BEGIN')
            _Evidence(connection, report['snapshot_id']).list(evidence)
        changes = {'kind': person_id, 'note': _json(sorted(evidence, key=_json))}
    else:
        _require(person_id is None and evidence is None, "撤回操作只继承当前历史")
    record = {'record_id': 'person_revision_' + uuid4().hex, 'target': target, 'action': action, 'changes': changes,
              'supersedes': entry['heads'], 'author': author, 'reason': reason,
              'created_at': datetime.now(timezone.utc).isoformat()}
    return corrections.append_record(ledger, record, expected_heads=entry['heads'], require_registered_target=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--sample', type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('build', 'register', 'status'):
        commands.add_parser(name)
    change = commands.add_parser('revise')
    change.add_argument('--target', required=True)
    change.add_argument('--revision', required=True)
    change.add_argument('--author', required=True)
    change.add_argument('--reason', required=True)
    change.add_argument('--action', required=True, choices=['replace', 'retract'])
    change.add_argument('--person-id')
    change.add_argument('--evidence', type=Path)
    args = parser.parse_args(argv)
    try:
        sample = json.loads(args.sample.read_bytes(), object_pairs_hook=corrections._unique_object)
        if args.command == 'status':
            result = corrections.report_status(args.ledger)
        elif args.command == 'revise':
            evidence = (json.loads(args.evidence.read_bytes(), object_pairs_hook=corrections._unique_object)
                        if args.evidence else None)
            result = revise(args.db, args.ledger, sample, args.target, revision=args.revision,
                            author=args.author, reason=args.reason, action=args.action,
                            person_id=args.person_id, evidence=evidence)
        else:
            command = register if args.command == 'register' else build
            result = command(args.db, args.ledger, sample)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
