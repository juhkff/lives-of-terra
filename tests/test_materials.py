from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lot.materials import PERSON_VIEWS, TOPIC_VERSION, VIEW_VERSION, build, query, query_topic


FIXTURE = Path(__file__).parent / 'fixtures/material_views.json'
RAW = FIXTURE.parents[2] / 'data/records/raw.sqlite3'
CONTEXT = FIXTURE.with_name('material_context.json')


class MaterialsTest(unittest.TestCase):
    def setUp(self):
        self.sample = json.loads(FIXTURE.read_text(encoding='utf-8'))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / 'sample.db'
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.executescript('''
            CREATE TABLE snapshot(snapshot_id,source_commit);
            CREATE TABLE source_file(snapshot_id,file_id,path,sha256,line_count,raw_bytes);
            CREATE TABLE source_line(file_id,line_number,byte_start,byte_end,PRIMARY KEY(file_id,line_number));
        ''')
        snapshot = self.sample['snapshot_id']
        conn.execute('INSERT INTO snapshot VALUES (?,?)', (snapshot, 'fake'))
        for event, fid in self.sample['files'].items():
            conn.execute('INSERT INTO source_file VALUES (?,?,?,?,?,?)', (snapshot, fid, event, 'fake', 510, b'x'*510))
            conn.executemany('INSERT INTO source_line VALUES (?,?,?,?)', ((fid,n,n-1,n) for n in range(1,511)))
        conn.commit()

    def test_background_and_shared_revision(self):
        report = build(self.db, self.sample)
        chen = query(report, 'person', '陈')['items']
        talulah = query(report, 'person', '塔露拉')['items']
        self.assertEqual([row['role'] for row in chen], ['前情','本人','本人','回应对象','本人'])
        self.assertEqual(talulah[0]['role'], '本人')
        self.assertEqual(chen[0]['revision'], talulah[0]['revision'])
        naming = query(report, 'event', 'naming')['items']
        self.assertEqual([r['event'] for r in naming], ['promise']*2 + ['naming']*3)
        self.assertEqual([r['role'] for r in naming[:2]], ['前情']*2)
        self.assertEqual(naming[1]['revision'], query(report, 'person', '维什戴尔')['items'][1]['revision'])

    def test_branch_and_merge(self):
        report = build(self.db, self.sample)
        rows = query(report, 'person', '博士')['items']
        self.assertEqual([r['material_id'] for r in rows], ['weapon','gaze','reach','protect'])
        self.assertEqual([[ref['line_start'] for ref in r['controls']] for r in rows],
                         [[168,169],[168,173],[168,176],[168,179]])
        self.assertIn('汇合', rows[-1]['condition'])
        self.assertNotIn('weapon', [row['material_id'] for row in query(report, 'person', '阿米娅')['items']])
        for condition in [None, 169, 176, 171]:
            self.sample['materials']['gaze']['condition'] = condition
            with self.assertRaises(ValueError):
                build(self.db, self.sample)

    def test_append_move_withdraw_and_stale(self):
        initial = build(self.db, self.sample)
        key = 'possibility'
        change = dict(material_id=key, supersedes=initial['materials'][key]['revision'], author='test',
                      reason='撤销前情关联', value=dict(self.sample['materials'][key], context_for=[]))
        self.sample['changes'].append(change)
        updated = build(self.db, self.sample)
        self.assertNotIn(key, updated['indexes']['event']['naming'])
        self.assertIn(key, updated['indexes']['event']['promise'])
        self.assertIn(('event','naming'), updated['history'][key][-1]['affected'])
        self.assertEqual(len(updated['history'][key][-1]['affected']), 4)
        self.sample['changes'].append(dict(change, value=None, reason='撤回'))
        with self.assertRaisesRegex(ValueError, '基准'):
            build(self.db, self.sample)
        self.sample['changes'][-1]['supersedes'] = updated['materials'][key]['revision']
        final = build(self.db, self.sample)
        self.assertEqual(len(final['history'][key]), 3)
        self.assertEqual(final['history'][key][:1], initial['history'][key])
        self.assertNotIn(key, final['materials'])
        self.assertFalse(any(key in ids for table in final['indexes'].values() for ids in table.values()))
        self.assertEqual(query(initial,'person','陈'), query(final,'person','陈'))

    def test_ambiguous_identity_and_invalid_source(self):
        self.sample['people']['other'] = '陈'
        report = build(self.db, self.sample)
        with self.assertRaisesRegex(ValueError, '重名'):
            query(report, 'person', '陈')
        self.assertFalse(query(report, 'person', 'other')['items'])
        self.sample['materials']['credit']['lines'] = [511]
        with self.assertRaisesRegex(ValueError, '超出'):
            build(self.db, self.sample)
        self.sample['snapshot_id'] = 'unknown'
        with self.assertRaisesRegex(ValueError, '快照'):
            build(self.db, self.sample)

    def context_sample(self):
        sample = json.loads(CONTEXT.read_text(encoding='utf-8'))
        sample['materials'] = {k: sample['materials'][k] for k in ('grip', 'answer', 'resign', 'brother')}
        sample['files']['bill'] = self.sample['files']['deck']
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute('CREATE TABLE display_name_occurrence(file_id,line_number,raw_name)')
            conn.executemany('INSERT INTO display_name_occurrence VALUES (?,?,?)', [
                (sample['files']['bill'], n, name) for n, name in
                [(464, '战士比尔？'), (466, '费斯特'), (117, '费斯特'), (357, '战士比尔')]])
        return sample

    def topic_sample(self):
        sample = self.context_sample()
        sample.pop('questions')
        sample.update(version=TOPIC_VERSION, topics=[])
        for item in sample['materials'].values():
            item.pop('selection')
        base = build(self.db, sample)
        pid = query(base, 'person', '费斯特')['key']
        for topic, keys in [('identity', ['brother', 'grip']), ('loss', ['resign', 'grip'])]:
            picks = {k: dict(basis=base['materials'][k]['revision'], reason='前情') for k in keys}
            sample['topics'].append(dict(topic_id=topic, person_id=pid, picks=picks, question=topic,
                                         author='test', reason='初选', supersedes=None))
        return sample

    def view_sample(self):
        sample = self.topic_sample()
        sample.update(version=VIEW_VERSION, topics=[])
        for item in sample['materials'].values():
            item['views'] = {pid: {'本人言行' if role == '本人' else '他人提及': '试验'}
                             for pid, role in item['roles'].items()}
        return sample

    def test_views_validate_attribution_and_scope(self):
        sample = self.view_sample()
        report = build(self.db, sample)
        self.assertEqual(report['materials']['grip']['raw_name'], '战士比尔？')
        with self.assertRaises(ValueError):
            query(report, 'event', 'bill', view='本人言行')
        with self.assertRaises(ValueError):
            query(build(self.db, self.sample), 'person', '陈', view='他人提及')
        item = sample['materials']['grip']
        pid = next(iter(item['roles']))
        for views in [{}, {pid: {'本人言行': '错认'}}, {pid: {'他人提及': ' '}},
                      {pid: {'关联经历': '无事件'}}, {pid: {'未知': '试验'}}]:
            with self.subTest(views=views), self.assertRaises(ValueError):
                build(self.db, dict(sample, materials={'grip': dict(item, views=views)}))

    def test_view_correction_and_withdrawal(self):
        sample = self.view_sample()
        before = build(self.db, sample)
        revision = before['materials']['grip']['revision']
        pid = query(before, 'person', '费斯特')['key']
        sample['topics'].append(dict(topic_id='test', person_id=pid, question='试验', author='test',
                                     reason='试验', supersedes=None, picks={'grip': dict(basis=revision, reason='试验')}))
        value = dict(sample['materials']['grip'], text='对方询问为何被抓住')
        edit = dict(material_id='grip', supersedes=revision, author='test', reason='修订', value=value)
        sample['changes'].append(edit)
        after = build(self.db, sample)
        current = after['materials']['grip']['revision']
        self.assertNotEqual(current, revision)
        self.assertEqual(query_topic(after, 'test')['pending'][0]['status'], '待复核')
        for kind, name, view in [('event', 'bill', None), ('person', pid, '他人提及')]:
            rows = query(after, kind, name, view=view)['items']
            self.assertEqual([r['revision'] for r in rows if r['material_id']=='grip'], [current])
        sample['changes'].append(dict(edit, supersedes=current, value=None))
        final = build(self.db, sample)
        self.assertIn((pid, '他人提及'), final['history']['grip'][-1]['affected_views'])
        self.assertEqual(query_topic(final, 'test')['pending'][0]['status'], '已撤回')
        self.assertNotIn('grip', [r['material_id'] for r in query(final, 'person', pid)['items']])

    @unittest.skipUnless(RAW.exists(), '无本机原文库')
    def test_person_views_real(self):
        sample = json.loads(FIXTURE.with_name('material_person_views.json').read_text(encoding='utf-8'))
        report = build(RAW, sample)
        person = query(report, 'person', '维娜')
        self.assertEqual(person['view_counts'], dict(zip(PERSON_VIEWS, [5, 2, 4, 4])))
        self.assertEqual(len(person['items']), 8)
        def pick(p, view, key):
            return next(row for row in query(report, 'person', p, view=view)['items'] if row['material_id']==key)
        reminder = pick('维娜', '他人提及', 'reminder')
        self.assertEqual(reminder['raw_name'], '摩根')
        self.assertEqual(reminder['revision'], pick('摩根', '本人言行', 'reminder')['revision'])
        self.assertEqual(reminder['revision'], pick('达格达', '共同事件', 'reminder')['revision'])
        reply = pick('维娜', '关联经历', 'standby')
        self.assertEqual([r['line_start'] for r in reply['controls']], [244, 245])
        self.assertIn('surface', reply['related_events'])
        self.assertEqual(reply, pick('维娜', '本人言行', 'standby'))
        item = sample['materials']['standby']
        sample['changes'].append(dict(material_id='standby', author='test', reason='取消关联',
            supersedes=reply['revision'], value=dict(item, context_for=[], views={'p01': {'本人言行': '答话'}})))
        edited = build(RAW, sample)
        self.assertEqual(query(edited, 'person', '维娜')['view_counts']['关联经历'], 3)
        self.assertIn(('p01', '关联经历'), edited['history']['standby'][-1]['affected_views'])
        self.assertNotIn('standby', edited['indexes']['event']['surface'])
        self.assertIn('standby', edited['indexes']['event']['ready'])

    def test_topic_edit_is_local(self):
        sample = self.topic_sample()
        before = build(self.db, sample)
        edit = dict(sample['topics'][0], picks={}, reason='清空选材',
                    supersedes=query_topic(before, 'identity')['topic_revision'])
        sample['topics'].append(edit)
        after = build(self.db, sample)
        self.assertEqual(before['history'], after['history'])
        self.assertEqual(query_topic(before, 'loss'), query_topic(after, 'loss'))
        self.assertEqual(after['dependent_topics']['grip'], ['loss'])
        self.assertFalse(query_topic(after, 'identity')['items'])
        self.assertEqual(after['topic_history']['identity'][:1], before['topic_history']['identity'])
        sample['topics'].append(edit)
        with self.assertRaisesRegex(ValueError, '选材基准'):
            build(self.db, sample)

    def test_topic_shared_correction_and_withdrawal(self):
        sample = self.topic_sample()
        before = build(self.db, sample)
        change = dict(material_id='grip', author='test', reason='核对发言',
                      supersedes=before['materials']['grip']['revision'],
                      value=dict(sample['materials']['grip'], text='对方询问缘由'))
        sample['changes'].append(change)
        after = build(self.db, sample)
        for topic in ('loss', 'identity'):
            result = query_topic(after, topic)
            self.assertEqual([r['status'] for r in result['pending']], ['待复核'])
            self.assertNotIn('grip', [r['material_id'] for r in result['items']])
        pick = dict(basis=after['materials']['grip']['revision'], reason='重新核对')
        edit = dict(sample['topics'][0], picks=dict(sample['topics'][0]['picks'], grip=pick),
                    supersedes=query_topic(after, 'identity')['topic_revision'])
        sample['topics'].append(edit)
        confirmed = build(self.db, sample)
        self.assertFalse(query_topic(confirmed, 'identity')['pending'])
        self.assertEqual(query_topic(after, 'loss'), query_topic(confirmed, 'loss'))
        sample['changes'].append(dict(change, supersedes=pick['basis'], value=None))
        withdrawn = build(self.db, sample)
        for topic in withdrawn['dependent_topics']['grip']:
            self.assertEqual(query_topic(withdrawn, topic)['pending'][0]['status'], '已撤回')

    def test_topic_keeps_branch_and_names(self):
        sample = self.topic_sample()
        sample['decisions']['bill'] = dict(line=100, predicates={'105': '选项一', '200': '汇合'})
        for item in sample['materials'].values():
            item['condition'] = 105 if item['speaker_line'] < 200 else 200
        base = build(self.db, dict(sample, topics=[]))
        for entry in sample['topics']:
            for key, pick in entry['picks'].items():
                pick['basis'] = base['materials'][key]['revision']
        first = build(self.db, sample)
        rows = {r['material_id']: r for r in query_topic(first, 'loss')['items']}
        self.assertEqual(rows['resign']['condition'], '选项一')
        self.assertEqual(rows['grip']['condition'], '汇合')
        self.assertEqual([r['line_start'] for r in rows['grip']['controls']], [100, 200])
        self.assertEqual(rows['grip']['evidence'][0]['raw_name'], '战士比尔？')
        edit = dict(sample['topics'][0], picks={}, reason='重新选材',
                    supersedes=query_topic(first, 'identity')['topic_revision'])
        sample['topics'].append(edit)
        self.assertEqual(query_topic(first, 'loss'), query_topic(build(self.db, sample), 'loss'))

    def test_topic_basis_and_person(self):
        sample = self.topic_sample()
        with self.assertRaisesRegex(ValueError, '未知选材'):
            query_topic(build(self.db, sample), 'unknown')
        entry = sample['topics'][0]
        for patch in [dict(person_id='other'), dict(picks={'grip': entry['picks']['brother']}),
                      dict(picks={'grip': dict(entry['picks']['grip'], reason='')})]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                build(self.db, dict(sample, topics=[dict(entry, **patch)]))

    @unittest.skipUnless(RAW.exists(), '无本机原文库')
    def test_topic_story(self):
        sample = json.loads(FIXTURE.with_name('material_topics.json').read_text(encoding='utf-8'))
        report = build(RAW, sample)
        self.assertEqual(len(report['materials']), 20)
        self.assertEqual(report, build(RAW, sample))
        for topic, count in [('identity', 13), ('loss', 14)]:
            view = query_topic(report, topic)
            self.assertFalse(view['pending'])
            items = {r['material_id']: r for r in view['items']}
            self.assertEqual(len(items), count)
            self.assertTrue(items['brother']['unresolved_reason'])
            self.assertEqual(items['grip']['raw_name'], '战士比尔？')
            self.assertEqual(items['answer']['revision'], report['materials']['answer']['revision'])
            self.assertEqual(items['last']['role'], '背景')
        self.assertEqual(items['taunt']['lines'], [372, 373])
        self.assertFalse(query(report, 'person', '比尔')['items'])

    def test_unresolved_speech(self):
        sample = self.context_sample()
        sample['materials']['answer']['lines'] = [464, 466]
        report = build(self.db, sample)
        answer = report['materials']['answer']
        self.assertEqual(answer['raw_name'], '费斯特')
        self.assertEqual([r['raw_name'] for r in answer['evidence']], ['战士比尔？', '费斯特'])
        self.assertEqual(query(report, 'person', '比尔')['items'], [])
        self.assertEqual(report['materials']['brother']['raw_name'], '战士比尔')
        self.assertEqual(report['materials']['grip']['raw_name'], '战士比尔？')
        pid = next(iter(sample['materials']['answer']['roles']))
        for key, error in [('brother', '未定'), ('grip', '疑问署名')]:
            item = sample['materials'][key]
            item['roles'][pid] = '本人'
            if key == 'grip':
                item['unresolved_reason'] = None
            with self.assertRaisesRegex(ValueError, error):
                build(self.db, sample)
            item['roles'][pid] = '回应对象'

    def test_selection_replay(self):
        sample = self.context_sample()
        report = build(self.db, sample)
        focused = query(report, 'person', '费斯特', focus=True)
        self.assertEqual(focused['omitted'], 1)
        self.assertEqual([r['material_id'] for r in focused['items']], ['grip', 'answer', 'brother'])
        pid = focused['key']
        value = dict(sample['materials']['brother'], selection={pid: dict(tier='扩展', reason='试验')})
        sample['changes'].append(dict(material_id='brother', value=value, author='test', reason='调整关联',
                                      supersedes=report['materials']['brother']['revision']))
        updated = build(self.db, sample)
        self.assertEqual(query(updated, 'person', pid, focus=True)['omitted'], 2)
        self.assertEqual(len(query(updated, 'event', 'bill')['items']), 4)
        self.assertEqual(updated['history']['brother'][-1]['affected'], [('event', 'bill'), ('person', pid)])
        self.assertEqual(updated['materials']['answer'], report['materials']['answer'])
        sample['questions'][pid] = '另一个问题'
        with self.assertRaisesRegex(ValueError, '基准'):
            build(self.db, sample)

    def test_context_requires_speaker_and_selection(self):
        sample = self.context_sample()
        with self.assertRaisesRegex(ValueError, '未设置'):
            query(build(self.db, sample), 'person', '比尔', focus=True)
        for patch in [dict(speaker_line=466), dict(lines=[465], speaker_line=465),
                      dict(selection={}), dict(unresolved_reason=' ')]:
            bad = dict(sample['materials']['grip'], **patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                build(self.db, dict(sample, materials={'grip': bad}))

    @unittest.skipUnless(RAW.exists(), '无本机原文库')
    def test_context_source(self):
        sample = json.loads(CONTEXT.read_text(encoding='utf-8'))
        report = build(RAW, sample)
        self.assertEqual(report, build(RAW, sample))
        self.assertEqual(report['materials']['submission']['raw_name'], '特蕾西娅')
        self.assertFalse(query(report, 'person', '特蕾西娅')['items'])
        self.assertFalse(query(report, 'person', '比尔')['items'])
        for key, item in report['materials'].items():
            if item['unresolved_reason'] is None:
                self.assertEqual([report['people'][pid] for pid, role in item['roles'].items()
                                  if role == '本人'], [item['raw_name']], key)
        for person, event, size in [('费斯特', 'bill', 11), ('阿米娅', 'dream', 10)]:
            items = query(report, 'person', person, focus=True)['items']
            self.assertEqual(len(items), size)
            self.assertTrue(all(r['event'] == event for r in items))

    @unittest.skipUnless(RAW.exists(), '无本机原文库')
    def test_pinned_story(self):
        report = build(RAW, self.sample)
        self.assertEqual(report['source_commit'], '7e560050b03c34661db1d322d008733072352b2a')
        self.assertEqual(build(RAW, self.sample), report)
        conn = sqlite3.connect(RAW.as_uri() + '?mode=ro', uri=True)
        self.addCleanup(conn.close)
        for key, word in [('hatred','我的仇恨已经杀了太多人'), ('doubt','后悔'), ('arrest-order','我要先逮捕你'),
                          ('credit','并肩战斗'), ('mercenary','只代表一个雇佣兵'), ('possibility','说不定'),
                          ('timing','恐怕'), ('gift','维什戴尔'), ('announcement','以后我就叫维什戴尔了'),
                          ('weapon','炮铳'), ('gaze','看着你'), ('reach','虚无'), ('protect','Mon3tr')]:
            refs = report['materials'][key]['evidence']
            raw, = conn.execute('SELECT raw_bytes FROM source_file WHERE file_id=?', (refs[0]['file_id'],)).fetchone()
            self.assertIn(word, ''.join(raw[r['byte_start']:r['byte_end']].decode() for r in refs))
