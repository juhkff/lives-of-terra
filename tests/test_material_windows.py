from pathlib import Path
import sqlite3
import tempfile
import unittest

from lot.material_windows import nearby, search, windows
from lot.raw import query_lines

RAW = Path(__file__).parents[1] / 'data/records/raw.sqlite3'


class MaterialWindowsTest(unittest.TestCase):
    def test_merge_clip_and_blank_lines(self):
        spans = windows([' 甲 ', '', '甲', '乙', ' 甲乙'], '甲', 1, '乙')
        self.assertEqual(spans, [dict(start=1, end=5, hits=[1, 3, 5], follow_hits=[4, 5],
                                      source='1 甲\n2 \n3 甲\n4 乙\n5 甲乙')])

    def test_follow_requires_primary_in_same_file(self):
        self.assertEqual(windows(['乙'], '甲', 0, '乙'), [])
        spans = windows(['乙', '中间', '甲'], '甲', 0, '乙')
        self.assertEqual([s['source'] for s in spans], ['1 乙', '3 甲'])
        self.assertEqual(spans[0]['hits'], [])
        self.assertEqual(spans[0]['follow_hits'], [1])

    def test_invalid_input(self):
        for args in [(' ', 0), ('甲', -1), ('甲', 1, ''), ('甲', 1.5)]:
            with self.assertRaises(ValueError):
                windows([], *args)
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing.db'
            with self.assertRaises(sqlite3.OperationalError):
                search(missing, '甲')
            self.assertFalse(missing.exists())

    def test_nearby_uses_hit_distance_not_merged_span(self):
        self.assertFalse(nearby(windows(['甲', '', '乙'], '甲', 1, '乙'), 1))
        self.assertTrue(nearby(windows(['甲', '乙'], '甲', 1, '乙'), 1))
        with self.assertRaises(ValueError):
            search(RAW, '甲', near_only=True)

    @unittest.skipUnless(RAW.is_file(), '需要固定原文快照')
    def test_nearby_keeps_distant_reply(self):
        report = search(RAW, '磐蟹', follow='老比尔', near_only=True)
        spans = {Path(f['path']).stem: f['windows'] for f in report['files'] if f['windows']}
        self.assertEqual(set(spans), {'level_main_10-09_beg', 'level_main_10-12_end',
                                      'level_main_10-13_beg'})
        self.assertIn(474, spans['level_main_10-12_end'][-1]['follow_hits'])

    @unittest.skipUnless(RAW.is_file(), '需要固定原文快照')
    def test_vina_retrieval_and_conditional_reply(self):
        def addresses(term, radius=25, **options):
            report = search(RAW, term, radius, **options)
            return {(Path(f['path']).stem, n)
                    for f in report['files'] for w in f['windows']
                    for n in range(w['start'], w['end'] + 1)}

        evidence = {
            '06': [101, 113, 122, 124, 125],
            '08': [208, 244, 245, 247, 248, 250, 251],
            '10': [104, 108, 109, 113, 117, 120, 122, 137, 140, 144, 146, 152],
            '12': [125, 127, 129, 131],
        }
        paired = addresses('锤子', follow='维娜', near_only=True)
        name = addresses('维娜')
        speaker = addresses('[name="推进之王"]', 8)
        for stage, numbers in evidence.items():
            for n in numbers:
                key = (f'level_main_10-{stage}_beg', n)
                self.assertEqual(key in paired, stage == '06')
                self.assertEqual(key in name, stage in ('06', '10'))
                self.assertIn(key, speaker)
        # These are separate events despite the same speaker or object word.
        self.assertIn(('level_main_10-13_beg', 195), speaker)
        self.assertIn(('level_main_10-12_beg', 139), speaker)
        self.assertNotIn(('level_main_10-13_beg', 457), speaker)
        self.assertIn(('level_main_10-13_beg', 457), addresses('锤子'))

    @unittest.skipUnless(RAW.is_file(), '需要固定原文快照')
    def test_real_evidence_windows(self):
        for follow, total in [(None, 408), ('老比尔', 640)]:
            report = search(RAW, '磐蟹', follow=follow)
            seen = set()
            hits = []
            for f in report['files']:
                for w in f['windows']:
                    name = Path(f['path']).stem
                    hits.extend((name, n) for n in w['hits'])
                    lines = query_lines(RAW, f['file_id'], w['start'], w['end'])['lines']
                    self.assertEqual(w['source'], '\n'.join(
                        f"{row['line_number']} {row['text'].strip()}" for row in lines))
                    seen.update((name, row['line_number']) for row in lines)
            self.assertEqual(len(seen), total)
            self.assertEqual(hits, [('level_main_10-02_end', 296), ('level_main_10-06_beg', 32),
                                    ('level_main_10-09_beg', 314), ('level_main_10-12_end', 335),
                                    ('level_main_10-13_beg', 504), ('level_main_10-14_end', 216),
                                    ('level_main_10-14_end', 389), ('level_st_10-02', 67)])
            for n in (464, 466, 474):
                self.assertEqual(('level_main_10-12_end', n) in seen, bool(follow))
