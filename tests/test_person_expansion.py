"""Human-reviewed identity cases and independently frozen raw source anchors."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from lot import compact, person_mapping


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / 'fixtures'
DATABASE = ROOT / 'data/records/raw.sqlite3'
EXPANSION = json.loads((FIXTURES / 'person_expansion.json').read_bytes())
MANIFEST = EXPANSION['manifest']
CASES = EXPANSION['cases']


def case_mentions():
    for case in CASES:
        for expected in case['expected']:
            yield case['file_id'], expected


class PersonExpansionManifestTests(unittest.TestCase):
    def test_standalone_manifest_preserves_pilot_and_covers_each_new_gold_row(self):
        pilot = json.loads((FIXTURES / 'person_sample.json').read_bytes())
        self.assertEqual(MANIFEST['snapshot_id'], pilot['snapshot_id'])
        for collection in ('people', 'aliases', 'mentions', 'generic_names'):
            self.assertEqual(MANIFEST[collection][:len(pilot[collection])], pilot[collection])
        additions = [{'file_id': file_id, 'line': row['line']} for file_id, row in case_mentions()]
        self.assertCountEqual(MANIFEST['mentions'][len(pilot['mentions']):], additions)
        self.assertEqual(len({(row['file_id'], row['line']) for row in additions}), 22)
        self.assertEqual(sum(row['person_id'] is None for _, row in case_mentions()), 6)
        frozen_addresses = {(case['file_id'], span['line_start'], span['line_end'])
                            for case in CASES for span in case['evidence']}
        for collection in ('people', 'aliases'):
            for record in MANIFEST[collection][len(pilot[collection]):]:
                for evidence in record['evidence']:
                    address = evidence['file_id'], evidence['line_start'], evidence['line_end']
                    self.assertIn(address, frozen_addresses)


@unittest.skipUnless(DATABASE.is_file(), '缺少固定原文库')
class PersonExpansionSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = EXPANSION['source']
        with closing(sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True)) as db:
            cls.snapshot = db.execute('SELECT source_commit, inventory_sha256 FROM snapshot WHERE snapshot_id=?',
                                      (MANIFEST['snapshot_id'],)).fetchone()
            cls.contents = {
                item['file_id']: db.execute('SELECT path, raw_bytes FROM source_file WHERE file_id=? AND snapshot_id=?',
                                            (item['file_id'], MANIFEST['snapshot_id'])).fetchone()
                for item in source['files']
            }

    def test_frozen_addresses_and_literal_branch_controls(self):
        source = EXPANSION['source']
        self.assertEqual(self.snapshot, (source['source_commit'], source['inventory_sha256']))
        lines = {}
        for expected in source['files']:
            file_id = expected['file_id']
            with self.subTest(path=expected['path']):
                path, content = self.contents[file_id]
                self.assertEqual(path, expected['path'])
                self.assertEqual(sha256(content).hexdigest(), expected['sha256'])
                # Locate physical lines directly in the BLOB, independently of the SQL index and converter.
                lines[file_id] = [match for match in re.finditer(rb'[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$', content)]

        converted = {file_id: compact.convert_story(content)['segments']
                     for file_id, (_, content) in self.contents.items()}
        for case in CASES:
            file_id = case['file_id']
            _, content = self.contents[file_id]
            for expected in case['evidence']:
                start, end = expected['line_start'], expected['line_end']
                with self.subTest(case=case['case'], start=start, end=end):
                    begin, finish = lines[file_id][start - 1].start(), lines[file_id][end - 1].end()
                    self.assertEqual((begin, finish), (expected['byte_start'], expected['byte_end']))
                    self.assertEqual(sha256(content[begin:finish]).hexdigest(), expected['sha256'])

            for expected in case['controls']:
                line, key, value = expected['line'], expected['key'], expected['value']
                with self.subTest(case=case['case'], control=line):
                    raw_line = lines[file_id][line - 1].group().decode()
                    self.assertIn(f'{key}="{value}"', raw_line)
                    segment = converted[file_id][line - 1]
                    self.assertEqual(segment['line_start'], line)
                    self.assertEqual(segment['kind'], expected['kind'])
                    self.assertEqual(segment['attributes'][key], value)

            for expected in case['expected']:
                line = expected['line']
                with self.subTest(case=case['case'], dialogue=line):
                    raw_line = lines[file_id][line - 1].group().decode()
                    raw_name = expected['raw_name']
                    self.assertTrue(raw_line.startswith(f'[name="{raw_name}"]'))
                    segment = converted[file_id][line - 1]
                    self.assertEqual(segment['line_start'], line)
                    self.assertEqual(segment['speaker'], raw_name)

    def test_person_report_keeps_scopes_and_unresolved_mentions_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            ledger = Path(temp) / 'person.sqlite3'
            report = person_mapping.build(DATABASE, ledger, MANIFEST)
            self.assertFalse(ledger.exists())
        self.assertEqual(report['snapshot_id'], MANIFEST['snapshot_id'])
        self.assertEqual(report['source_commit'], EXPANSION['source']['source_commit'])
        entries = {(item['target']['source']['file_id'], item['target']['source']['line_start']): item
                   for item in report['mentions']}
        self.assertEqual(len(entries), 38)
        self.assertEqual(sum(entry['person_id'] is None for entry in entries.values()), 8)
        pilot_gold = json.loads((FIXTURES / 'person_sample_gold.json').read_bytes())
        for expected in pilot_gold['expected']:
            entry = entries[expected['file_id'], expected['line']]
            with self.subTest(pilot=expected['file_id'], line=expected['line']):
                self.assertEqual(entry['target']['automatic']['text'], expected['raw_name'])
                self.assertEqual(entry['person_id'], expected['person_id'])
        for case in CASES:
            file_id = case['file_id']
            frozen = {(span['line_start'], span['line_end']): span for span in case['evidence']}
            for expected in case['expected']:
                line, person_id = expected['line'], expected['person_id']
                with self.subTest(case=case['case'], line=line):
                    entry = entries[file_id, line]
                    self.assertEqual(entry['target']['automatic']['text'], expected['raw_name'])
                    self.assertEqual(entry['person_id'], person_id)
                    self.assertEqual(entry['reason'], expected['reason'])
                    self.assertEqual(entry['candidate_ids'], [] if person_id is None else [person_id])
                    self.assertEqual(bool(entry['alias_rules']), person_id is not None)
                    location = entry['target']['source']
                    self.assertEqual({key: location[key] for key in frozen[line, line]}, frozen[line, line])
                    for alias in entry['alias_rules']:
                        for support in alias['evidence']:
                            span = frozen[support['line_start'], support['line_end']]
                            self.assertEqual({key: support[key] for key in span}, span)
