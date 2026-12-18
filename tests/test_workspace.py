from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lot import workspace as ws


class WorkspaceTests(unittest.TestCase):
    def test_entry_files(self):
        for name in ws.REQUIRED:
            self.assertTrue((ws.ROOT / name).is_file(), name)
        preset = json.loads((ws.ROOT / '.agents/presets/material-trial.json').read_text(encoding='utf-8'))
        self.assertIsNone(preset['run']['model'])
        self.assertFalse(preset['run']['tools'])

    def test_offline(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()), patch('shutil.which', return_value='git'):
            root = Path(directory)
            self.assertFalse(ws.check(root))
            for name in ws.REQUIRED:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).touch()
            self.assertTrue(ws.check(root))
            self.assertFalse(ws.check(root, require_raw=True))
            self.assertFalse((root / 'data').exists())

    def test_non_raw_database(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'other.sqlite3'
            path.touch()
            with self.assertRaises(ValueError):
                ws.snapshot_count(path)
            self.assertEqual(path.read_bytes(), b'')

    def test_render_literal(self):
        text = '1 ${question}\n2 $100\n'
        output = ws.render('extract', dict(cast='甲、乙', question='选择？', source=text))
        self.assertTrue(output.endswith('原文如下\n' + text))
        rows = {'3': [[1], [], ['甲？'], '问。']}
        self.assertTrue(ws.render('select', dict(question='谁？', candidates=rows)).endswith(
            '{"3": [[1], [], ["甲？"], "问。"]}'))
        self.assertTrue(ws.render('review', dict(source=text, candidates=rows)).endswith(text))

    def test_malformed_input(self):
        with self.assertRaises(ValueError):
            json.loads('{"2":0,"2":1}', object_pairs_hook=ws.unique_fields)
        row = [[1], [], [], '问。']
        for bad in [{}, {'1': row, '0': row}, {'3': row, '2': row}, {'1': row + ['扩展']},
                    {'1': [[True], [], [], '问。']}, {'1': [[], [], [], '问。']}]:
            with self.assertRaises(ValueError):
                ws.render('select', dict(question='谁？', candidates=bad))
        with self.assertRaises(ValueError):
            ws.render('extract', dict(source='1 甲', cast='甲'))

    def test_roles_speaker_and_evidence(self):
        payload = dict(person='乙', targets=[8], source='6 [name="甲"]乙来了。\n7 [dialog]\n8 [name="甲"]她赢了。')
        self.assertIn(payload['source'], ws.render('roles', payload))
        row = [8, '甲', '未定', '被提及', '甲回忆乙获胜', [6, 8]]
        ws.validate_roles(payload, [row])
        for invalid in [[], [row, row], [[8]], [[6, *row[1:]]], [[8, '乙', *row[2:]]],
                        [[*row[:3], '本人', *row[4:]]], [[*row[:-1], [6]]],
                        [[*row[:-1], [5, 8]]], [[*row[:-1], [8, 8]]]]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ws.validate_roles(payload, invalid)

    def test_roles_invalid_source(self):
        source = '1 [name="甲"]乙呢？\n2 [dialog]'
        for targets in [[], [True], [1, 1], [2], [3]]:
            with self.assertRaises(ValueError):
                ws.render('roles', dict(person='乙', targets=targets, source=source))
        with self.assertRaises(ValueError):
            ws.render('roles', dict(person='乙', targets=[1], source=source+'\n'+source))

    def test_mention_examples(self):
        from lot.material_windows import search
        from lot.raw import query_lines

        raw = ws.ROOT / 'data/records/raw.sqlite3'
        if not raw.is_file():
            self.skipTest('需本机原文库')
        gold = json.loads((ws.ROOT / 'tests/fixtures/material_mentions.json').read_text(encoding='utf-8'))
        scope = search(raw, '推进之王', 0)
        self.assertEqual(scope['source_commit'], gold['source_commit'])
        for key, case in gold['cases'].items():
            path = f"zh_CN/gamedata/story/obt/main/level_main_10-{case['stage']}.txt"
            fid, = [f['file_id'] for f in scope['files'] if f['path'] == path]
            lines = query_lines(raw, fid, *case['range'])['lines']
            source = '\n'.join(f"{r['line_number']} {r['text'].strip()}" for r in lines)
            targets = [r[0] for r in case['expected']]
            payload = dict(person=gold['person'], targets=targets, source=source)
            names = ws._role_lines(source, targets)
            self.assertEqual([names[n] for n in targets], [r[1] for r in case['expected']])
            saved = ws.ROOT / 'data/derived/mentions-2026-12-18' / (key + '-roles')
            if (saved / 'parsed.json').is_file():
                self.compare_input(saved, 'roles', **payload)
                rows = json.loads((saved / 'parsed.json').read_text(encoding='utf-8'))
                ws.validate_roles(payload, rows)
                self.assertEqual([[r[0], r[1], r[3]] for r in rows], [r[:3] for r in case['expected']])

    def test_historical_inputs(self):
        # Optional private fixtures. Compare to actual requests, never invoke a model.
        data = ws.ROOT / 'data'
        context = data / 'derived/context-2026-12-18'
        topics = data / 'derived/topics-2026-12-18'
        raw = data / 'records/raw.sqlite3'
        if not (context.is_dir() and topics.is_dir() and raw.is_file()):
            self.skipTest('本机未保留第三、四轮试验输入或原文库')
        cases = [('10-12', '费斯特、洛洛、比尔、阿米娅', '费斯特如何判断眼前人的身份，怎样对待对方'),
                 ('13-08', '阿米娅、特蕾西娅、Logos、食腐者之王', '阿米娅如何回答预言')]
        with closing(sqlite3.connect(raw.as_uri() + '?mode=ro', uri=True)) as db:
            for scene, cast, question in cases:
                path = f'zh_CN/gamedata/story/obt/main/level_main_{scene}_end.txt'
                (fid, raw_bytes), = db.execute(
                    'SELECT file_id,raw_bytes FROM source_file JOIN snapshot USING(snapshot_id) '
                    'WHERE path=? AND source_commit=?', (path, ws.BASELINE.commit))
                lines = db.execute('SELECT line_number,byte_start,byte_end FROM source_line '
                                   'WHERE file_id=? ORDER BY line_number', (fid,))
                source = '\n'.join(f'{i} ' + raw_bytes[a:b].decode().strip() for i, a, b in lines)
                self.compare_input(context / scene, 'extract', cast=cast, question=question, source=source)
                rows = self.rows(context / scene)
                for mode in ['all', 'focus']:
                    candidates = {k: v[:4] for k, v in rows.items() if mode == 'all' or v[4] != '扩展'}
                    self.compare_input(context / (scene + mode), 'review', source=source, candidates=candidates)
        candidates = {k: v[:4] for k, v in self.rows(context / '10-12').items()}
        for name, question in [('identity', cases[0][2] + '？'),
                               ('loss', '面对队友的死和对老比尔的思念，费斯特作何反应，洛洛怎么回应他？')]:
            self.compare_input(topics / name, 'select', question=question, candidates=candidates)

    @staticmethod
    def rows(folder):
        lines = (folder / 'rows').read_text(encoding='utf-8').splitlines()
        return {key: json.loads(row) for key, row in (line.split(' ', 1) for line in lines)}

    def compare_input(self, folder, name, **fields):
        self.assertTrue(ws.render(name, fields).encode() == (folder / 'input').read_bytes(), folder)
