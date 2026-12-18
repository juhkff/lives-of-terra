import json
from pathlib import Path
import unittest

from lot.role_targets import discover, prepare
from lot.workspace import ROOT, render, validate_roles

RAW = ROOT / 'data/records/raw.sqlite3'
GOLD = Path(__file__).parent / 'fixtures/role_targets.json'


class TargetTests(unittest.TestCase):
    def test_dialogue_distance(self):
        lines = ['[name="甲"]等一下。', '[dialog]', '无署名的乙', '',
                 '[name="代号"]好。', '[name="甲"]乙？', '[name="乙？"]嗯。']
        result = discover(lines, ['乙', '代号'], 1)
        self.assertEqual(result['dialogue_count'], 4)
        self.assertEqual(result['targets'], [1, 5, 6, 7])
        self.assertEqual(discover(lines, ['乙', '代号'], 0)['targets'], [5, 6, 7])
        self.assertEqual(discover(lines, ['丙'])['targets'], [])
        self.assertEqual(result['hits'][-1], {'line': 7, 'terms': ['乙']})

    def test_arguments_and_versions(self):
        for names, radius in [(['甲'], -1), (['甲'], True), ([], 1), ([''], 0), (['甲', '甲'], 1)]:
            with self.assertRaises(ValueError):
                discover([], names, radius)
        payload = dict(person='甲', targets=[2], source='1 [dialog]\n2 [name="乙"]你们来。')
        self.assertNotEqual(render('roles', payload), render('roles-v2', payload))
        self.assertTrue(render('roles-v2', payload).endswith(payload['source']))
        validate_roles(payload, [[2, '乙', '未定', '待核', '或为同行者', [2]]])

    @unittest.skipUnless(RAW.is_file(), '需要固定原文库')
    def test_complete_files(self):
        gold = json.loads(GOLD.read_text(encoding='utf-8'))
        totals = {radius: [0, 0] for radius in (0, 1, 2, 4)}
        for stage, roles in gold['cases'].items():
            report = prepare(RAW, stage, gold['names'])
            self.assertEqual(report['source_commit'], gold['source_commit'])
            payload = report['payload']
            numbered = payload['source'].split('\n')
            self.assertEqual(len(numbered), report['line_count'])
            lines = [line.split(' ', 1)[1] for line in numbered]
            expected = {n for numbers in roles.values() for n in numbers}
            self.assertTrue(expected <= set(payload['targets']))
            for radius, counts in totals.items():
                targets = discover(lines, gold['names'], radius)['targets']
                counts[0] += len(targets)
                counts[1] += len(expected.intersection(targets))
            for suffix, template in [('', 'roles'), ('-v2', 'roles-v2')]:
                folder = ROOT / 'data/derived/targets-2026-12-18' / (stage + suffix)
                if (folder / 'parsed.json').is_file():
                    self.assertEqual(render(template, payload).encode(), (folder / 'input').read_bytes())
                    validate_roles(payload, json.loads((folder / 'parsed.json').read_text(encoding='utf-8')))
        self.assertEqual(totals, {0: [26, 26], 1: [44, 36], 2: [53, 37], 4: [71, 39]})
