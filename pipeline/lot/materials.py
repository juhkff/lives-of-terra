"""Replay a reviewed story sample into event and person reading views."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

from . import person_mapping as mapping

VERSION = 'material-views-v1'
CONTEXT_VERSION = 'material-context-v2'
TOPIC_VERSION = 'material-topics-v3'
VIEW_VERSION = 'material-person-views-v4'
PERSON_VIEWS = ('本人言行', '他人提及', '共同事件', '关联经历')


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _labels(items):
    _check(isinstance(items, dict) and items and all(mapping._string(k) and mapping._string(v)
                                                   for k, v in items.items()), '编号与名称须非空')


def _dialogue(source, sample, item, refs):
    """Check a reviewed speech attribution independently of its reading relevance."""
    roles = item['roles']
    n = item['speaker_line']
    _check(type(n) is int and n in item['lines'], '发言行须属于直接证据')
    # Supporting lines can have a different (including uncertain) speaker.
    names = {}
    for ref in refs:
        row = source.db.execute('SELECT raw_name FROM display_name_occurrence WHERE file_id=? AND line_number=?',
                                (ref['file_id'], ref['line_start'])).fetchone()
        names[ref['line_start']] = ref['raw_name'] = row[0] if row else None
    label = names[n]
    _check(mapping._string(label), '发言行无署名')
    reason = item['unresolved_reason']
    if reason is None:
        _check('?' not in label and '？' not in label, '疑问署名须保留未定')
        _check(list(roles.values()).count('本人') == 1, '对话须标出一位发言者')
    else:
        _check(mapping._string(reason) and '本人' not in roles.values(), '未定发言须说明原因且不能归为本人')

    if sample['version'] in (TOPIC_VERSION, VIEW_VERSION):
        return dict(raw_name=label)
    selection = item['selection']
    questions = sample['questions']
    _check(isinstance(selection, dict) and selection.keys() == questions.keys() & roles.keys(),
           '逐人标明查阅问题的取舍')
    for person, choice in selection.items():
        mapping._keys(choice, 'tier', 'reason')
        _check(mapping._string(choice['reason']) and choice['tier'] in ('必要', '扩展'), '缺少取舍层级或理由')
    return dict(raw_name=label, questions={k: questions[k] for k in selection})


def _check_views(item):
    """Each reviewed link is specific to one person and material revision."""
    views = item['views']
    _check(isinstance(views, dict) and views.keys() == item['roles'].keys(), '请逐人标明查阅入口')
    for pid, reasons in views.items():
        _labels(reasons)
        _check(reasons.keys() <= set(PERSON_VIEWS), '未知人物查阅入口')
        own = item['roles'][pid] == '本人'
        _check(('本人言行' in reasons) == own, '本人言行须与主体一致')
        _check(not (own and '他人提及' in reasons), '本人发言不能兼作他人提及自己')
        _check('共同事件' not in reasons or len(item['roles']) > 1, '共同事件须标出相关人物')
        _check('关联经历' not in reasons or item['context_for'], '关联经历须指向其他事件')


def _resolve(source, sample, item):
    dialogue = sample['version'] in (CONTEXT_VERSION, TOPIC_VERSION, VIEW_VERSION)
    extra = ('speaker_line', 'unresolved_reason') if dialogue else ()
    if sample['version'] == CONTEXT_VERSION:
        extra += ('selection',)
    if sample['version'] == VIEW_VERSION:
        extra += ('views',)
    mapping._keys(item, 'event', 'roles', 'text', 'lines', 'condition', 'context_for', *extra)
    event, roles = item['event'], item['roles']
    _check(mapping._string(event) and event in sample['events'], '未知事件')
    _check(mapping._string(item['text']), '材料内容为空')
    _labels(roles)
    _check(roles.keys() <= sample['people'].keys(), '未知人物')
    allowed = {'本人', '观察者', '回应对象', '前情', '背景'}
    if sample['version'] == VIEW_VERSION:
        allowed.update(('被提及', '参与者', '受影响者'))
        _check_views(item)
    _check(set(roles.values()) <= allowed, '未知人物角色')
    if not dialogue:
        _check('本人' in roles.values(), '请标出言行主体')
    related = item['context_for']
    _check(isinstance(related, list) and all(mapping._string(key) and key in sample['events']
                                            for key in related), '未知关联事件')
    _check(event not in related and len(set(related)) == len(related), '事件关联重复')
    file_id = sample['files'][event]
    lines = item['lines']
    _check(isinstance(lines, list) and lines and all(type(n) is int for n in lines)
           and sorted(set(lines)) == lines, '直接证据行须按序列出，不可重复')

    def line(n):
        return source.reference(dict(file_id=file_id, line_start=n, line_end=n))

    refs = [line(n) for n in lines]
    condition = item['condition']
    guards = []
    if event not in sample['decisions']:
        _check(condition is None, '无选项事件不能指定分支')
    else:
        # Scope is annotated by the reviewer. Keep both control lines separate from dialogue.
        decision = sample['decisions'][event]
        mapping._keys(decision, 'line', 'predicates')
        predicates = decision['predicates']
        _labels(predicates)
        _check(type(condition) is int and str(condition) in predicates, '须显式指定分支或汇合行')
        _check(type(decision['line']) is int and decision['line'] < condition < lines[0]
               and not any(condition < int(n) <= lines[-1] for n in predicates), '证据跨越分支')
        guards = [line(decision['line']), line(condition)]
        condition = predicates[str(condition)]
    metadata = _dialogue(source, sample, item, refs) if dialogue else {}
    return {**deepcopy(item), **metadata, 'condition': condition, 'controls': guards, 'evidence': refs}


def _targets(item):
    if item is None:
        return set()
    events = [item['event'], *item['context_for']]
    return {('event', k) for k in events} | {('person', k) for k in item['roles']}


def build(db: Path, sample: dict) -> dict:
    """Rebuild the two indexes from the same revision chain and pinned raw snapshot."""
    _check(isinstance(sample, dict), '无效样本')
    version = sample.get('version')
    extra = ('topics',) if version in (TOPIC_VERSION, VIEW_VERSION) else ()
    if version == CONTEXT_VERSION:
        extra = ('questions',)
    mapping._keys(sample, 'version', 'snapshot_id', 'people', 'events', 'files', 'decisions',
                  'reviewer', 'materials', 'changes', *extra)
    _check(version in (VERSION, CONTEXT_VERSION, TOPIC_VERSION, VIEW_VERSION) and mapping._string(sample['reviewer']),
           '核对版本和复核来源')
    for name in ('people', 'events', 'files'):
        _labels(sample[name])
    if version == CONTEXT_VERSION:
        _labels(sample['questions'])
        _check(sample['questions'].keys() <= sample['people'].keys(), '查阅问题涉及未知人物')
    _check(sample['files'].keys() == sample['events'].keys() and isinstance(sample['decisions'], dict)
           and sample['decisions'].keys() <= sample['events'].keys(), '事件来源不完整')
    _check(isinstance(sample['materials'], dict) and isinstance(sample['changes'], list), '材料格式错误')
    history, current = {}, {}
    with mapping._source_db(db) as conn:
        conn.execute('BEGIN')
        snapshot = sample['snapshot_id']
        _check(mapping._string(snapshot), '无效的原文快照')
        row = conn.execute('SELECT source_commit FROM snapshot WHERE snapshot_id=?', (snapshot,)).fetchone()
        _check(row is not None, '原文快照不存在')
        source = mapping._Evidence(conn, snapshot)

        def append(key, item, previous, author, reason):
            _check(mapping._string(key) and mapping._string(author) and mapping._string(reason), '缺少编号、来源或理由')
            before = current.get(key)
            resolved = None if item is None else _resolve(source, sample, item)
            entry = dict(material_id=key, supersedes=previous, author=author, reason=reason,
                         value=resolved, affected=sorted(_targets(before) | _targets(resolved)))
            if version == VIEW_VERSION:
                entry['affected_views'] = sorted({(pid, view) for value in (before, resolved) if value
                                                  for pid, reasons in value['views'].items() for view in reasons})
            revision = mapping._digest([version, snapshot, entry])
            history.setdefault(key, []).append({**entry, 'revision': revision})
            current[key] = None if resolved is None else dict(resolved, material_id=key, revision=revision)

        for key, item in sample['materials'].items():
            _check(item is not None, '初始材料不得为空')
            append(key, item, None, sample['reviewer'], '原文对读')
        for change in sample['changes']:
            mapping._keys(change, 'material_id', 'supersedes', 'author', 'reason', 'value')
            key = change['material_id']
            _check(mapping._string(key) and key in history and
                   change['supersedes'] == history[key][-1]['revision'], '更正基准已变化或材料不存在')
            _check(current[key] is not None or change['value'] is not None, '不可重复撤回')
            append(key, change['value'], change['supersedes'], change['author'], change['reason'])

    indexes = {'event': {k: [] for k in sample['events']}, 'person': {k: [] for k in sample['people']}}
    active = {key: item for key, item in current.items() if item is not None}
    for key, item in active.items():
        for kind, target in _targets(item):
            indexes[kind][target].append(key)
    report = dict(version=version, snapshot_id=snapshot, source_commit=row[0], people=dict(sample['people']),
                  events=dict(sample['events']), history=history, materials=active, indexes=indexes)
    if version == CONTEXT_VERSION:
        report['questions'] = dict(sample['questions'])
    if version in (TOPIC_VERSION, VIEW_VERSION):
        _replay_topics(report, sample['topics'])
    return report


def _replay_topics(report, entries):
    """Keep editorial snapshots separate from the material revisions they cite."""
    _check(isinstance(entries, list), '主题记录须为列表')
    history = {}
    for entry in entries:
        mapping._keys(entry, 'topic_id', 'person_id', 'question', 'picks', 'author', 'reason', 'supersedes')
        _check(all(mapping._string(entry[k]) for k in ('topic_id', 'person_id', 'question', 'author', 'reason')),
               '主题、人物、问题、来源与理由须非空')
        pid, topic = entry['person_id'], entry['topic_id']
        chain = history.setdefault(topic, [])
        _check(pid in report['people'] and (not chain or pid == chain[-1]['person_id']), '主题人物不匹配')
        _check(entry['supersedes'] == (chain[-1]['revision'] if chain else None), '选材基准已变化')
        _check(isinstance(entry['picks'], dict), '主题选材格式错误')
        for key, pick in entry['picks'].items():
            mapping._keys(pick, 'basis', 'reason')
            _check(mapping._string(pick['reason']), '缺少选材理由')
            _check(any(r['revision'] == pick['basis'] and r['value'] is not None
                       and pid in r['value']['roles'] for r in report['history'].get(key, ())),
                   '选材未对应该人物的有效材料修订')
        revision = mapping._digest([report['version'], report['snapshot_id'], entry])
        chain.append(dict(deepcopy(entry), revision=revision))
    dependents = {k: [] for k in report['history']}
    for topic, chain in history.items():
        for key in chain[-1]['picks']:
            dependents[key].append(topic)
    report.update(topic_history=history, dependent_topics=dependents)


def query_topic(report, topic):
    _check(topic in report.get('topic_history', {}), '未知选材主题')
    head = report['topic_history'][topic][-1]
    result = query(report, 'person', head['person_id'])
    current = {r['material_id']: r for r in result['items']}
    items, pending = [], []
    for key, revisions in report['history'].items():
        if key not in head['picks']:
            continue
        pick = head['picks'][key]
        latest = revisions[-1]
        if latest['revision'] != pick['basis']:
            pending.append(dict(material_id=key, basis=pick['basis'], revision=latest['revision'],
                                status='已撤回' if latest['value'] is None else '待复核'))
        else:
            items.append(dict(current[key], selection_reason=pick['reason']))
    result.pop('view_counts', None)
    return dict(result, kind='topic', topic_id=topic, question=head['question'],
                topic_revision=head['revision'], items=items, pending=pending)


def query(report, kind, name, *, focus=False, view=None):
    classified = kind == 'person' and report['version'] == VIEW_VERSION
    if view is not None:
        _check(classified and view in PERSON_VIEWS, '请用已标注四种入口的人物样本和有效入口名')
    labels = report[{'person': 'people', 'event': 'events'}[kind]]
    matches = [key for key, label in labels.items() if label == name]
    if name not in labels:
        _check(len(matches) == 1, '名称未知或重名，请用编号查询')
        name = matches[0]
    if focus:
        _check(kind == 'person' and name in report.get('questions', {}), '该入口未设置人物查阅问题')
    items = []
    counts = dict.fromkeys(PERSON_VIEWS, 0)
    for key in report['indexes'][kind][name]:
        item = report['materials'][key]
        if classified:
            for category in item['views'][name]:
                counts[category] += 1
            if view is not None and view not in item['views'][name]:
                continue
        if focus and item['selection'][name]['tier'] == '扩展':
            continue
        if kind == 'person':
            role = item['roles'][name]
        else:
            role = '本事件' if name == item['event'] else '前情'
        items.append(dict(deepcopy(item), role=role, event_label=report['events'][item['event']],
                          participants=[{'person_id': k, 'label': report['people'][k], 'role': v}
                                        for k, v in item['roles'].items()]))
        if classified:
            items[-1]['view_reasons'] = items[-1].pop('views')[name]
            items[-1]['related_events'] = {k: report['events'][k] for k in item['context_for']}
    result = {k: report[k] for k in ('version', 'snapshot_id', 'source_commit')} | dict(
        kind=kind, key=name, label=labels[name], items=items)
    if classified:
        result['view_counts'] = counts
        if view is not None:
            result['view'] = view
    if focus:
        result['question'] = report['questions'][name]
        result['omitted'] = len(report['indexes'][kind][name]) - len(items)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--sample', type=Path, required=True)
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument('--focus', action='store_true', help='按预设人物问题只列必要材料')
    filters.add_argument('--view', choices=PERSON_VIEWS, help='按已复核的人物材料入口筛选')
    group = parser.add_mutually_exclusive_group(required=True)
    for kind in ('person', 'event', 'history', 'topic', 'topic-history', 'dependents'):
        group.add_argument('--' + kind)
    group.add_argument('--list', action='store_true')
    args = parser.parse_args(argv)
    if args.focus and args.person is None:
        parser.error('--focus 只用于 --person')
    if args.view and args.person is None:
        parser.error('--view 只用于 --person')
    try:
        report = build(args.db, json.loads(args.sample.read_text(encoding='utf-8')))
        if args.list:
            result = {k: report[k] for k in ('events', 'people')}
            if report['version'] == VIEW_VERSION:
                result['views'] = list(PERSON_VIEWS)
            if 'topic_history' in report:
                result['topics'] = {k: v[-1]['question'] for k, v in report['topic_history'].items()}
        elif args.topic is not None:
            result = query_topic(report, args.topic)
        elif args.topic_history is not None:
            _check(args.topic_history in report.get('topic_history', {}), '未知选材主题')
            result = report['topic_history'][args.topic_history]
        elif args.dependents is not None:
            _check(args.dependents in report.get('dependent_topics', {}), '未知主题材料')
            result = report['dependent_topics'][args.dependents]
        elif args.history is not None:
            _check(args.history in report['history'], '未知材料编号')
            result = report['history'][args.history]
        elif args.person is not None:
            result = query(report, 'person', args.person, focus=args.focus, view=args.view)
        else:
            result = query(report, 'event', args.event)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
