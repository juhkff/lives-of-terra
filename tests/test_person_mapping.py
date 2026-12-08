"""Source validation, scoped identity and append-only correction."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from lot import corrections, person_mapping as mapping, raw, structured
from lot.json_fields import parse_fields


FIRST = 'person_' + '1' * 32
SECOND = 'person_' + '2' * 32
ROOT = Path(__file__).resolve().parents[1]


def ref(file_id, start, end=None):
    return {'file_id': file_id, 'line_start': start, 'line_end': start if end is None else end}


def alias(alias_id, file_id, start, end, name, person_id):
    return dict(alias_id=alias_id, file_id=file_id, start=start, end=end, name=name,
                person_id=person_id, evidence=[ref(file_id, start, end)])


class PersonMappingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.db = self.root / 'raw.sqlite3'
        self.ledger = self.root / 'person.sqlite3'
        self.content = ('[name="同名"]甲\r\n[name="同名"]乙\r[name="另一名"]丙\n'
                        '[name="队长"]丁\n[name="char_empty"]戊\n'
                        '[Character(name="资源")]\n[name="陌生人"]己').encode()
        with closing(raw._open_database(self.db)) as conn, conn:
            structured._extension(conn)
            for snapshot in ('snapshot', 'other'):
                conn.execute('INSERT INTO snapshot VALUES (?,?,?,?,?,?,?)',
                             (snapshot, 'repo', snapshot, 'date', 'version', '0' * 64, '{}'))
            for file_id, snap in [('story', 'snapshot'), ('second', 'snapshot'), ('other', 'other')]:
                self.add_file(conn, file_id, snap, raw.STORY_PREFIX + file_id + '.txt', self.content)
            data = '{"name":"人物"}'.encode()
            self.add_file(conn, 'json', 'snapshot', 'table.json', data)
            fields = parse_fields(data)
            conn.execute('INSERT INTO json_document VALUES (?,?,?)', ('json', structured.PARSER_VERSION, len(fields)))
            conn.executemany('INSERT INTO json_field VALUES (?,?,?,?,?,?,?)', [
                (str(i), 'json', structured.PARSER_VERSION, f.pointer, f.json_type, f.byte_start, f.byte_end)
                for i, f in enumerate(fields)])
        self.sample = {'snapshot_id': 'snapshot', 'generic_names': ['队长'],
                       'people': [dict(person_id=FIRST, label='甲', evidence=[ref('story', 1),
                                   dict(file_id='json', pointer='/name', parser_version=structured.PARSER_VERSION)]),
                                  dict(person_id=SECOND, label='乙', evidence=[ref('story', 2)])],
                       'aliases': [alias('first', 'story', 1, 1, '同名', FIRST),
                                   alias('second', 'story', 2, 2, '同名', SECOND),
                                   alias('alternative', 'story', 3, 3, '另一名', FIRST)],
                       'mentions': [dict(file_id='story', line=n) for n in (1, 2, 3, 4, 5, 7)]
                       + [dict(file_id='second', line=1)]}

    @staticmethod
    def add_file(conn, file_id, snapshot, path, data):
        spans = raw._line_spans(data)
        conn.execute('INSERT INTO source_file VALUES (?,?,?,?,?,?,?)',
                     (file_id, snapshot, path, sha256(data).hexdigest(), len(data), data, len(spans)))
        for number, begin, end in spans:
            conn.execute('INSERT INTO source_line VALUES (?,?,?,?)', (file_id, number, begin, end))
            name = raw._display_name(data[begin:end])
            if name is not None:
                conn.execute('INSERT INTO display_name_occurrence VALUES (?,?,?)', (file_id, number, name))

    def report(self, *, register=False):
        return (mapping.register if register else mapping.build)(self.db, self.ledger, self.sample)

    @staticmethod
    def entries(report):
        return {(entry['target']['source']['file_id'], entry['target']['source']['line_start']): entry
                for entry in report['mentions']}

    def revise(self, entry, person_id=FIRST, *, action='replace', evidence=None):
        return mapping.revise(self.db, self.ledger, self.sample, entry['target']['target_id'],
                              revision=entry['revision'], author='验收者', reason='查对证据', action=action,
                              person_id=person_id, evidence=evidence)

    def test_scopes_aliases_unresolved_and_exact_provenance(self):
        before = self.db.read_bytes()
        report = self.report()
        matches = self.entries(report)
        for key, person_id, reason in [
            (('story', 1), FIRST, 'scoped_alias'), (('story', 2), SECOND, 'scoped_alias'),
            (('story', 3), FIRST, 'scoped_alias'), (('story', 4), None, 'generic'),
            (('story', 5), None, 'placeholder'), (('story', 7), None, 'missing_evidence'),
            (('second', 1), None, 'missing_evidence'),
        ]:
            with self.subTest(key=key):
                entry = matches[key]
                self.assertEqual((entry['person_id'], entry['reason']), (person_id, reason))
                source = entry['target']['source']
                self.assertEqual(sha256(self.content[source['byte_start']:source['byte_end']]).hexdigest(), source['sha256'])
        field = next(item for item in report['people'][0]['evidence'] if 'pointer' in item)
        self.assertEqual(field['sha256'], sha256('"人物"'.encode()).hexdigest())
        self.sample['mentions'].reverse()
        self.sample['aliases'].reverse()
        self.sample['people'].reverse()
        self.assertEqual(self.report(), report)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(self.ledger.exists())

    def test_overlap_keeps_support_and_conflicting_people_unresolved(self):
        self.sample['aliases'].append(alias('same', 'story', 1, 2, '同名', FIRST))
        matches = self.entries(self.report())
        self.assertEqual(matches['story', 1]['person_id'], FIRST)
        self.assertEqual(len(matches['story', 1]['alias_rules']), 2)
        self.assertIsNone(matches['story', 2]['person_id'])
        self.assertEqual(matches['story', 2]['reason'], 'ambiguous')
        self.assertEqual(matches['story', 2]['candidate_ids'], [FIRST, SECOND])

    def test_bad_input_and_source_versions_are_rejected(self):
        original = deepcopy(self.sample)
        variations = [
            ('missing_source', lambda s: s['mentions'].append(dict(file_id='bad', line=1))),
            ('no_name', lambda s: s['mentions'].append(dict(file_id='story', line=6))),
            ('other_snapshot', lambda s: s['mentions'].append(dict(file_id='other', line=1))),
            ('duplicate', lambda s: s['mentions'].append(s['mentions'][0])),
            ('off_end', lambda s: s['aliases'][0].update(end=100)),
            ('bool_line', lambda s: s['mentions'][0].update(line=True)),
            ('unlocal_support', lambda s: s['aliases'][0].update(evidence=[ref('story', 7)])),
            ('missing_reference', lambda s: s['people'][0].update(evidence=[])),
            ('bad_pointer', lambda s: s['people'][0]['evidence'][1].update(pointer='/missing')),
            ('wrong_parser', lambda s: s['people'][0]['evidence'][1].update(parser_version='v2')),
            ('bad_id', lambda s: s['people'][0].update(person_id='char_001')),
            ('bad_person', lambda s: s['aliases'][0].update(person_id=[])),
            ('placeholder_as_alias', lambda s: s['aliases'][0].update(name=' CHAR_EMPTY ')),
        ]
        for name, mutate in variations:
            with self.subTest(name=name):
                self.sample = deepcopy(original)
                mutate(self.sample)
                with self.assertRaises(mapping.MappingError):
                    self.report()

    def test_corrections_history_impact_withdrawal_and_rebuild(self):
        before = self.report(register=True)
        starting = self.entries(before)
        generic = starting['story', 4]
        self.revise(generic, evidence=[ref('story', 1, 4)])
        current = self.report(register=True)
        corrected = self.entries(current)['story', 4]
        self.assertEqual(corrected['person_id'], FIRST)
        self.assertEqual(corrected['target']['automatic']['text'], '队长')
        self.assertEqual(corrected['correction_evidence'][0]['line_end'], 4)
        self.assertEqual(corrected['history'][0]['reason'], '查对证据')
        status = {r['report_id']: r for r in corrections.report_status(self.ledger)['reports']}
        self.assertEqual(status[before['report_id']]['stale_scopes'], [generic['target']['scope_id']])
        self.assertEqual(status[current['report_id']]['status'], 'current')
        with self.assertRaises(corrections.StaleNodeError):
            self.revise(generic, SECOND, evidence=[ref('story', 2)])
        self.revise(corrected, None, action='retract')
        withdrawn = self.entries(self.report())['story', 4]
        self.assertEqual((withdrawn['person_id'], withdrawn['correction_status']), (None, 'withdrawn'))
        self.assertEqual(len(withdrawn['history']), 2)
        self.assertEqual(self.entries(self.report())['story', 2], starting['story', 2])
        replay = self.root / 'replayed.sqlite3'
        corrections.import_bundle(replay, corrections.export_bundle(self.ledger))
        self.assertEqual(self.report(), mapping.build(self.db, replay, self.sample))

    def test_revision_evidence_and_placeholder_guard(self):
        entries = self.entries(self.report(register=True))
        with self.assertRaises(mapping.MappingError):
            self.revise(entries['story', 5], evidence=[ref('story', 1)])
        for bad in (None, [], [ref('other', 1)], [ref('story', 1)] * 2):
            with self.subTest(evidence=bad), self.assertRaises(mapping.MappingError):
                self.revise(entries['story', 4], evidence=bad)
        self.revise(entries['story', 1], None, evidence=[ref('story', 1)])
        overridden = self.entries(self.report())['story', 1]
        self.assertIsNone(overridden['person_id'])
        self.assertEqual(overridden['correction_status'], 'applied')
        self.revise(overridden, None, action='retract')
        self.assertEqual(self.entries(self.report())['story', 1]['person_id'], FIRST)

    def test_alias_baseline_revisions_invalidate_exact_affected_occurrences(self):
        historical = deepcopy(self.sample)
        first = self.report(register=True)
        old = self.entries(first)['story', 1]
        self.revise(old, SECOND, evidence=[ref('story', 2)])
        edited = self.report(register=True)
        self.sample['aliases'][0]['person_id'] = SECOND
        rebuilt = self.report(register=True)
        current = self.entries(rebuilt)['story', 1]
        self.assertIsNone(current['person_id'])
        self.assertEqual(current['correction_status'], 'needs_review')
        stale = {r['report_id']: r for r in corrections.report_status(self.ledger)['reports']}[edited['report_id']]
        self.assertEqual(stale['stale_scopes'], [current['target']['scope_id']])
        self.assertEqual(stale['metadata']['aliases'], edited['aliases'])
        old_revision = self.entries(edited)['story', 1]
        with self.assertRaises(corrections.StaleNodeError):
            mapping.revise(self.db, self.ledger, historical, old_revision['target']['target_id'],
                           revision=old_revision['revision'], author='验收者', reason='过期基准', action='replace',
                           person_id=FIRST, evidence=[ref('story', 1)])

    def test_concurrent_same_mention_saves_only_one(self):
        entry = self.entries(self.report(register=True))['story', 4]
        barrier = threading.Barrier(2)
        append = corrections.append_record

        def racing_append(*args, **kwargs):
            barrier.wait(timeout=5)
            return append(*args, **kwargs)

        def attempt(person_id):
            try:
                self.revise(entry, person_id, evidence=[ref('story', 4)])
            except corrections.StaleNodeError:
                return 'stale'
            return 'saved'

        with patch.object(corrections, 'append_record', racing_append), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(attempt, [FIRST, SECOND]), ['saved', 'stale'])
        self.assertEqual(len(corrections.export_bundle(self.ledger)['records']), 1)

    def test_imported_competing_heads_require_explicit_resolution(self):
        initial = self.entries(self.report(register=True))['story', 4]
        self.revise(initial, FIRST, evidence=[ref('story', 4)])
        [record] = corrections.export_bundle(self.ledger)['records']
        fork = dict(record, record_id='second-editor', changes={**record['changes'], 'kind': SECOND})
        corrections.import_bundle(self.ledger, {'schema_version': 1, 'records': [fork]})
        conflicted = self.entries(self.report())['story', 4]
        self.assertEqual((conflicted['person_id'], conflicted['correction_status']), (None, 'conflict'))
        self.revise(conflicted, SECOND, evidence=[ref('story', 4)])
        resolved = self.entries(self.report())['story', 4]
        self.assertEqual((resolved['person_id'], resolved['correction_status']), (SECOND, 'applied'))
        winner = next(item for item in resolved['history'] if item['record_id'] in resolved['heads'])
        self.assertCountEqual(winner['supersedes'], [record['record_id'], 'second-editor'])

    def test_registration_required_and_new_alias_invalidates_prior_unresolved_result(self):
        initial = self.report()
        generic = self.entries(initial)['story', 4]
        with self.assertRaises(corrections.StaleNodeError):
            self.revise(generic, evidence=[ref('story', 4)])
        self.assertFalse(self.ledger.exists())
        self.report(register=True)
        old_sample = deepcopy(self.sample)
        self.sample['aliases'].append(alias('new', 'story', 4, 4, '队长', SECOND))
        current = self.report(register=True)
        self.assertEqual(self.entries(current)['story', 4]['person_id'], SECOND)
        statuses = {row['report_id']: row for row in corrections.report_status(self.ledger)['reports']}
        self.assertEqual(statuses[initial['report_id']]['stale_scopes'], [generic['target']['scope_id']])
        with self.assertRaises(corrections.StaleNodeError):
            mapping.register(self.db, self.ledger, old_sample)

    def test_cli_register_revise_and_status(self):
        sample = self.root / 'sample.json'
        sample.write_text(json.dumps(self.sample), encoding='utf-8')
        evidence = self.root / 'evidence.json'
        evidence.write_text(json.dumps([ref('story', 4)]), encoding='utf-8')
        command = [sys.executable, '-m', 'lot.person_mapping', '--db', str(self.db), '--ledger', str(self.ledger),
                   '--sample', str(sample)]

        def invoke(*args):
            result = subprocess.run(command + list(args), cwd=ROOT, text=True, capture_output=True, check=True)
            return json.loads(result.stdout)

        report = invoke('register')
        entry = self.entries(report)['story', 4]
        self.assertEqual(invoke('revise', '--target', entry['target']['target_id'], '--revision', entry['revision'],
                                '--author', '验收者', '--reason', '查对证据', '--action', 'replace', '--person-id', FIRST,
                                '--evidence', str(evidence))['inserted'], 1)
        self.assertEqual(self.entries(invoke('build'))['story', 4]['person_id'], FIRST)
        self.assertEqual(invoke('status')['reports'][0]['status'], 'stale')


@unittest.skipUnless((ROOT / 'data/records/raw.sqlite3').is_file(), '缺少固定原文库')
class PersonSourceGoldTests(unittest.TestCase):
    def test_real_attributions_and_all_frozen_source_addresses(self):
        db = ROOT / 'data/records/raw.sqlite3'
        fixtures = ROOT / 'tests/fixtures'
        sample = json.loads((fixtures / 'person_sample.json').read_bytes())
        gold = json.loads((fixtures / 'person_sample_gold.json').read_bytes())
        with tempfile.TemporaryDirectory() as temp:
            ledger = Path(temp) / 'person.sqlite3'
            report = mapping.build(db, ledger, sample)
            self.assertFalse(ledger.exists())
        entries = PersonMappingTests.entries(report)
        self.assertEqual(len(entries), len(gold['expected']))
        self.assertEqual(report['source_commit'], gold['source']['source_commit'])
        self.assertEqual(report['snapshot_id'], gold['source']['snapshot_id'])
        self.assertEqual(sum(entry['person_id'] is not None for entry in entries.values()), 14)
        for row in gold['expected']:
            with self.subTest(name=row['raw_name'], line=row['line']):
                entry = entries[row['file_id'], row['line']]
                self.assertEqual(entry['target']['automatic']['text'], row['raw_name'])
                self.assertEqual(entry['person_id'], row['person_id'])
                if row['person_id'] is None:
                    self.assertEqual(entry['candidate_ids'], [])
                else:
                    self.assertEqual(entry['candidate_ids'], [row['person_id']])
                    self.assertTrue(entry['alias_rules'])
        self.assertEqual(len({entry['person_id'] for entry in entries.values()
                              if entry['target']['automatic']['text'] == '小女孩'}), 3)
        with mapping._source_db(db) as connection:
            source = gold['source']
            self.assertEqual(connection.execute('SELECT inventory_sha256 FROM snapshot WHERE snapshot_id=?',
                                                (source['snapshot_id'],)).fetchone()[0], source['inventory_sha256'])
            for file in source['files']:
                path, content = connection.execute('SELECT path, raw_bytes FROM source_file WHERE file_id=?',
                                                   (file['file_id'],)).fetchone()
                self.assertEqual(path, file['path'])
                self.assertEqual(sha256(content).hexdigest(), file['sha256'])
        for evidence in gold['source']['evidence']:
            with self.subTest(file=evidence['file_id'], line=evidence.get('line_start'), pointer=evidence.get('pointer')):
                if 'pointer' in evidence:
                    item = structured.query(db, evidence['file_id'], evidence['pointer'],
                                            parser_version=evidence['parser_version'], context_lines=0)
                    span = item['byte_start'], item['byte_end']
                    data = item['raw_text'].encode()
                else:
                    item = raw.query_lines(db, evidence['file_id'], evidence['line_start'], evidence['line_end'])
                    span = item['lines'][0]['byte_start'], item['lines'][-1]['byte_end']
                    data = item['text'].encode()
                self.assertEqual(span, (evidence['byte_start'], evidence['byte_end']))
                self.assertEqual(sha256(data).hexdigest(), evidence['sha256'])
        slot, variant = gold['extra_checks']
        refs = slot['evidence'][0]
        content = raw.query_lines(db, refs['file_id'], refs['line_start'], refs['line_end'])['text']
        self.assertTrue(all(resource in content for resource in slot['resource_ids']))
        phone = entries[refs['file_id'], 34]
        self.assertEqual(next(p['label'] for p in report['people'] if p['person_id'] == phone['person_id']), '米纳')
        fields = [structured.query(db, item['file_id'], item['pointer'], parser_version=item['parser_version'],
                                   context_lines=0)['value'] for item in variant['evidence'][:3]]
        self.assertEqual(fields[:2], ['char_002_amiya'] * 2)
        self.assertTrue(fields[2].startswith('char_1001_amiya2'))
        self.assertTrue(all(mapping.PERSON_ID.fullmatch(person['person_id']) for person in report['people']))
