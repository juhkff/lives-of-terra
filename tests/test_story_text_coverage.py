"""Real-source and exhaustive literal checks with independent byte boundaries."""

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unittest

from lot import compact
from story_text_oracle import NON_TEXT_HEADER, PREFIX, expected_settings, expected_text


ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'data/records/raw.sqlite3'
GOLD = ROOT / 'tests/fixtures/story_text_gold.json'
FOLLOWUP_GOLD = ROOT / 'tests/fixtures/story_followup_gold.json'
PLAYBACK_ENDPOINT_GOLD = ROOT / 'tests/fixtures/playback_endpoint_gold.json'
COMMIT = '7e560050b03c34661db1d322d008733072352b2a'
PHYSICAL = re.compile(rb'[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$')
LOCATION = ('line_start', 'line_end', 'byte_start', 'byte_end')


def sha(value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return hashlib.sha256(value).hexdigest()


def source_connection():
    return sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


class StoryTextBoundaryTests(unittest.TestCase):
    def test_extended_playback_keeps_out_of_scope_input_visible(self):
        lines = [
            '[Charslot(slot="l",posfrom="-1, .5",posto=" 0, 1 ",afrom="0",ato=1,isblock=true)]',
            '[PlaySound(key="s$1",channel="2",loop="false",delay=.2)]',
            '[StopSound(channel="2",fadetime=0.5)]',
            '[CharacterAction(name="left",type="exit",direction="right",block=false)]',
            '[Charslot(slot="l",posfrom="0,1")]',
            '[Charslot(slot="l",afrom=.5,ato=1.01)]',
            '[Charslot(slot="l",isblock=true)]尾随文字',
            '[PlaySound(key="s",channel=2)]',
            '[StopSound(channel="2",time=0.5)]',
            '[CharacterAction(name="left",type="exit")]',
            '[CharacterAction(name="middle",type="move",xpos=1,pwoer=2)]',
        ]
        raw = '\r\n'.join(lines).encode()
        segments = compact.convert_story(raw)['segments']
        for segment in segments[:4]:
            self.assertEqual(segment['kind'], 'cue')
            self.assertTrue(segment['rule'].endswith('-extended'))
            self.assertNotIn('speaker', segment)
            for key, value in segment['attributes'].items():
                self.assertIn(f'{key}={value}', segment['text'])
        self.assertEqual(segments[0]['attributes']['posto'], ' 0, 1 ')
        for original, segment in zip(lines[4:], segments[4:], strict=True):
            self.assertEqual((segment['kind'], segment['text']), ('unknown', original))
        self.assertTrue(all(s['kind'] == 'unknown' for s in compact.convert_story(raw, expand_body_commands=False)['segments']))

    def test_continued_settings_keep_body_and_every_physical_location(self):
        lines = ['[Tutorial(FocusX=1, \\', '  dialogHead="portrait]a",\\', '   dialogY=-.5)]  <b>文字</b>  ',
                 '[PopupDialog(dialoghead="portrait",\\', ' dialogx=2)] \\', '  另一行正文  ',
                 '[Predicate(references="1")]', '[name="明确署名"]普通对白']
        raw = ('\ufeff' + '\r\n'.join(lines[:4]) + '\r' + '\n'.join(lines[4:])).encode()
        report = compact.convert_story(raw)
        segments = report['segments']
        self.assertEqual(report['warnings'], [])
        self.assertEqual([s['kind'] for s in segments],
                         ['cue', 'cue', 'text', 'cue', 'cue', 'text', 'condition', 'dialogue'])
        self.assertEqual(segments[1]['attributes'], {'dialogHead': 'portrait]a'})
        self.assertEqual(segments[2]['text'], '  <b>文字</b>  ')
        self.assertEqual(segments[5]['text'], '  另一行正文  ')
        for i, (segment, location) in enumerate(zip(segments, PHYSICAL.finditer(raw), strict=True), 1):
            self.assertEqual(tuple(segment[k] for k in LOCATION), (i, i, *location.span()))
            self.assertEqual(segment['raw_text'].encode(), location.group())

    def test_ambiguous_settings_or_tails_keep_original_visible(self):
        groups = [
            ['[Tutorial(dialoghead="p",\\', ' FOCUSX=1, focusx=2)]正文'],
            ['[Tutorial(dialoghead="p",\\', ' focusx=1,\\', ' FOCUSX=2)]正文'],
            ['[Tutorial(dialoghead="p",\\', ' focusx=1,\\', '[Predicate(references="1")]', '原文'],
            ['[PopupDialog(dialoghead="p",\\', ' dialogx=1)] [Delay(time=1)]'],
            ['[Tutorial(dialoghead="p")] \\', ' ', '正文'],
            ['[Tutorial(dialoghead="p",\\', 'focusx=1,\\', 'focusy=1,\\', 'dialogx=1,\\', 'dialogy=1)]正文'],
            ['[Dialog(delay=1,style="other")]正文'],
            ['[Narration(delay="1")]正文'],
            ['[animtext(id="i",name="n",style="avg_both",pos="-1,2",block=true)]正文'],
            ['[Dialog] [Delay(time=1)]'],
        ]
        for lines in groups:
            with self.subTest(opener=lines[0]):
                report = compact.convert_story('\n'.join(lines).encode())
                self.assertEqual((report['segments'][0]['kind'], report['segments'][0]['text']), ('unknown', lines[0]))
                self.assertTrue(report['warnings'][0].startswith('第 1 行'))
                self.assertFalse(any(s['rule'].endswith('-continued') for s in report['segments']))
        self.assertEqual(compact.convert_story(b'[Tutorial(dialoghead="p",\\')['segments'][0]['kind'], 'unknown')
        self.assertEqual(compact.convert_story(b'[Narration] 123', expand_body_commands=False)['segments'][0]['kind'],
                         'unknown')

    def test_tail_variants_preserve_exact_text_and_only_explicit_speaker(self):
        lines = [
            '[MuLtIlInE(Delay=.2, Name="显示名",end=true)] 文字 ]\u2028第二段  ',
            '[multiline(end=true)] 无署名文字',
            '[PopupDialog(dialogHead="res]x", dialogX=-2)]  <b>提示</b> ',
            '[Sticker(text=" 一段\\n接上\\t下一项 ",id="asset",hidelog=true)]',
            '[Decision(options="选项甲",values="1")]',
            '[Predicate(references="1")]',
            '[name="另一显示名"]原样正文',
        ]
        raw = ('\ufeff' + '\r\n'.join(lines[:3]) + '\r' + '\n'.join(lines[3:])).encode('utf-8')
        result = compact.convert_story(raw)
        self.assertEqual(result['warnings'], [])
        self.assertEqual(b''.join(s['raw_text'].encode('utf-8') for s in result['segments']), raw)
        for index, line in enumerate(lines[:4]):
            segment = result['segments'][index]
            expected = expected_text(line)
            self.assertIsNotNone(expected)
            self.assertEqual({key: segment[key] for key in expected}, expected)
        segments = result['segments']
        self.assertEqual(segments[0]['text'], ' 文字 ]\u2028第二段  ')
        self.assertEqual(segments[0]['speaker'], '显示名')
        self.assertNotIn('speaker', segments[1])
        self.assertNotIn('speaker', segments[2])
        self.assertEqual(segments[3]['text'], r' 一段\n接上\t下一项 ')
        self.assertEqual([s['kind'] for s in segments[4:]], ['choice', 'condition', 'dialogue'])

    def test_unsupported_shapes_preserve_visible_source(self):
        lines = [
            '[multiline]', '[multiline]  ', '[multiline(name=asset)]正文',
            '[multiline(name="")]正文', '[multiline(end=false)]正文',
            '[multiline(delay=0)]正文', '[multiline(delay="0.2")]正文',
            '[multiline(style=x)]正文', '[multiline] [AnotherTag]正文',
            '[PopupDialog(dialogHead="asset")] \\',
            '[PopupDialog(dialogHead="asset",dialoghead="duplicate")]正文',
            '[PopupDialog(dialogHead="asset",unseen=1)]正文',
            '[PopupDialog(dialogX=1)]正文',
            '[Sticker(text=text)]', '[Sticker(text="", id="asset")]',
            r'[Sticker(text="存在\q转义")]', r'[Sticker(text="存在\n", id="bad\t")] ',
            r'[Sticker(text="存在\n", isblock=true)]', r'[Sticker(text="存在\n")]尾随',
            r'[Subtitle(text="保持\n未知")]',
        ]
        result = compact.convert_story(('\n'.join(lines) + '\n后续正文').encode('utf-8'))
        self.assertEqual(len(result['warnings']), len(lines))
        for segment, line in zip(result['segments'], lines):
            self.assertEqual((segment['kind'], segment['text']), ('unknown', line))
            self.assertIsNone(expected_text(line))
        self.assertEqual(result['segments'][-1]['text'], '后续正文')


@unittest.skipUnless(DB.exists(), '需要本地固定版本原文库')
class StoryTextSourceTests(unittest.TestCase):
    def test_frozen_real_text_and_context(self):
        fixture = json.loads(GOLD.read_text(encoding='utf-8'))
        self.assertEqual(fixture['source_commit'], COMMIT)
        self.assertEqual(set(fixture['candidates_sha256']), {'tail', 'sticker'})
        checked = set()
        with closing(source_connection()) as db:
            for case in fixture['cases']:
                path = case['path']
                with self.subTest(path=path, line=case['line']):
                    row = db.execute('''
                        SELECT f.raw_bytes, f.sha256, f.file_id
                        FROM source_file AS f JOIN snapshot AS s USING(snapshot_id)
                        WHERE f.path = ? AND s.source_commit = ?
                    ''', (path, COMMIT)).fetchone()
                    self.assertIsNotNone(row)
                    raw, digest, file_id = row
                    self.assertEqual(sha(raw), digest)
                    self.assertEqual(digest, case['file_sha256'])
                    physical = list(PHYSICAL.finditer(raw))
                    expand = Path(path).name != 'avg_segment_report.txt'
                    report = compact.convert_story(raw, expand_body_commands=expand)
                    contents = [m.group().decode().removesuffix('\n').removesuffix('\r') for m in physical]
                    if contents:
                        contents[0] = contents[0].removeprefix('\ufeff')
                    settings = expected_settings(contents) if expand else {}
                    if 'context_sha256' in case:
                        context = physical[case['line'] - 1:case['context_end_line']]
                        self.assertEqual(sha(raw[context[0].start():context[-1].end()]), case['context_sha256'])
                    for line in case['lines']:
                        number = line['line']
                        self.assertIn(number, range(1, len(physical) + 1))
                        target = physical[number - 1]
                        segment = report['segments'][number - 1]
                        self.assertEqual(sha(target.group()), line['raw_sha256'])
                        self.assertEqual(target.span(), (line['byte_start'], line['byte_end']))
                        self.assertEqual(tuple(segment[k] for k in LOCATION), (number, number, *target.span()))
                        indexed = db.execute('''
                            SELECT byte_start, byte_end FROM source_line WHERE file_id = ? AND line_number = ?
                        ''', (file_id, number)).fetchone()
                        self.assertEqual(indexed, target.span())
                        setting = settings.get(number - 1)
                        if setting:
                            self.assertEqual({key: segment[key] for key in setting}, setting)
                        else:
                            self.assertEqual(segment['kind'], line['kind'])
                            if 'text_sha256' in line:
                                self.assertEqual(sha(segment['text']), line['text_sha256'])
                        if 'speaker_sha256' in line:
                            self.assertEqual(sha(segment['speaker']), line['speaker_sha256'])
                        elif line['kind'] != 'dialogue':
                            self.assertNotIn('speaker', segment)
                        checked.add((path, number))
        self.assertEqual(len(fixture['cases']), 43)
        self.assertEqual(sum(len(c['lines']) for c in fixture['cases']), 141)
        self.assertGreaterEqual(len(checked), 125)

    def test_all_pinned_story_lines_for_literal_and_known_risky_shapes(self):
        counts = Counter()
        tail_rows = hashlib.sha256()
        playback = json.loads(PLAYBACK_ENDPOINT_GOLD.read_bytes())
        playback_digests = {command: hashlib.sha256() for command in playback['commands']}
        with closing(source_connection()) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            cursor = db.execute('''
                SELECT f.path, f.raw_bytes FROM source_file AS f JOIN snapshot AS s USING(snapshot_id)
                WHERE f.path GLOB 'zh_CN/gamedata/story/*.txt' AND s.source_commit = ?
                ORDER BY f.path
            ''', (COMMIT,))
            for path, raw in cursor:
                counts['files'] += 1
                counts['bytes'] += len(raw)
                auxiliary = Path(path).name == 'avg_segment_report.txt'
                report = compact.convert_story(raw, expand_body_commands=not auxiliary)
                physical = list(PHYSICAL.finditer(raw))
                segments = report['segments']
                if len(segments) != len(physical):
                    self.fail(f'物理行数量不符 {path}')
                counts['lines'] += len(segments)
                contents = [line.group().decode('utf-8').removesuffix('\n').removesuffix('\r') for line in physical]
                if contents:
                    contents[0] = contents[0].removeprefix('\ufeff')
                settings = {} if auxiliary else expected_settings(contents)
                warned = {int(w.split(' ')[1]) for w in report['warnings']}
                for number, (location, segment) in enumerate(zip(physical, segments), 1):
                    raw_line = location.group().decode('utf-8')
                    original = raw_line.removesuffix('\n').removesuffix('\r')
                    content = original.removeprefix('\ufeff') if number == 1 else original
                    kind = segment['kind']
                    rule = segment['rule']
                    setting = settings.get(number - 1)
                    if setting:
                        if any(segment.get(key) != value for key, value in setting.items()) or 'speaker' in segment:
                            self.fail(f'教程或弹窗字段边界不符 {path}:{number}')
                        counts[rule] += 1
                    elif rule.endswith('-continued') or rule == 'text.tutorial-tail':
                        self.fail(f'未获支持的教程或弹窗形态被转换 {path}:{number}')
                    if rule in {'text.dialog-tail', 'text.narration-tail', 'text.animtext-tail'}:
                        counts[rule] += 1
                        row = [path, number, *location.span(), sha(location.group()), sha(segment['text']),
                               segment['attributes']]
                        tail_rows.update((json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode())
                    extended = rule.endswith('-extended')
                    if extended:
                        command = rule.removeprefix('cue.').removesuffix('-extended')
                        counts[rule] += 1
                        if auxiliary or kind != 'cue' or 'speaker' in segment or number in warned:
                            self.fail(f'扩展演出分类或作用范围不符 {path}:{number}')
                        if any(f'{key}={value}' not in segment['text'] for key, value in segment['attributes'].items()):
                            self.fail(f'扩展演出提示缺少字面属性 {path}:{number}')
                        raw_sha = sha(location.group())
                        attrs_sha = sha(canonical(segment['attributes']))
                        if playback['commands'][command]['digest_type'] == 'evidence-array':
                            record = [path, number, *location.span(), raw_sha, attrs_sha]
                        else:
                            record = {'path': path, 'line': number, 'byte_start': location.start(), 'byte_end': location.end(),
                                      'raw_sha256': raw_sha, 'attrs_sha256': attrs_sha}
                        playback_digests[command].update(canonical(record) + b'\n')
                    if kind == 'unknown':
                        counts['unknown'] += 1
                        if segment['text'] != original or number not in warned:
                            self.fail(f'未知行丢失正文或告警 {path}:{number}')
                    elif not setting and content.strip(' \t') and not content.lstrip(' \t').startswith('['):
                        counts['plain'] += 1
                        if kind != 'text' or segment['text'] != content:
                            self.fail(f'普通正文变化 {path}:{number}')
                    if not setting and kind in {'cue', 'folded'}:
                        if not extended:
                            counts[kind] += 1
                        if not NON_TEXT_HEADER.fullmatch(content):
                            self.fail(f'演出提示或折叠行存在尾随内容 {path}:{number}')
                    prefix = PREFIX.match(content)
                    if prefix:
                        command = prefix[1].lower()
                        counts[command] += 1
                        expected = None if auxiliary or setting else expected_text(content)
                        if expected is None and not setting:
                            if kind != 'unknown':
                                self.fail(f'未获支持的形态被转换 {path}:{number}')
                        elif expected is not None:
                            counts[expected['rule']] += 1
                            if any(segment.get(key) != value for key, value in expected.items()):
                                self.fail(f'正文、署名、属性或规则不符 {path}:{number}')
                        if command == 'popupdialog' and content.rstrip(' \t').endswith('\\'):
                            end = number
                            while end <= len(physical) and physical[end - 1].group().rstrip(b'\r\n \t').endswith(b'\\'):
                                end += 1
                            if end > len(segments):
                                self.fail(f'续行弹窗缺少后续行 {path}:{number}')
                            following = segments[end - 1]
                            if following['kind'] != 'text' or not following['text'].strip(' \t'):
                                self.fail(f'续行弹窗正文丢失 {path}:{number}')
                            counts['popup_next_line'] += 1
        self.assertEqual((counts['files'], counts['lines'], counts['bytes']), (5893, 1164412, 68748339))
        self.assertEqual(counts['popup_next_line'], 42)
        self.assertEqual(counts['dialogue.multiline-name'], 2007)
        self.assertEqual(counts['text.multiline-tail'], 4)
        self.assertEqual(counts['text.popupdialog-tail'], 1837)
        self.assertEqual(counts['text.sticker-literal'], 3928)
        self.assertEqual((counts['cue'], counts['folded']), (421343, 221339))
        self.assertEqual((counts['text.dialog-tail'], counts['text.narration-tail'], counts['text.animtext-tail']),
                         (1774, 346, 265))
        self.assertEqual(tail_rows.hexdigest(), json.loads(FOLLOWUP_GOLD.read_bytes())['tail_rows_sha256'])
        for command, info in playback['commands'].items():
            self.assertEqual(counts[f'cue.{command}-extended'], info['accepted'], command)
            self.assertEqual(playback_digests[command].hexdigest(), info['accepted_sha256'], command)

    def test_frozen_playback_rows(self):
        fixture = json.loads(PLAYBACK_ENDPOINT_GOLD.read_bytes())
        self.assertEqual(fixture['source_commit'], COMMIT)
        with closing(source_connection()) as db:
            for case in fixture['cases']:
                path, number = case['path'], case['line']
                with self.subTest(path=path, line=number):
                    row = db.execute('''SELECT raw_bytes, file_id FROM source_file JOIN snapshot USING(snapshot_id)
                                        WHERE path=? AND source_commit=?''', (path, COMMIT)).fetchone()
                    self.assertIsNotNone(row)
                    raw, file_id = row
                    self.assertEqual(file_id, case['file_id'])
                    physical = list(PHYSICAL.finditer(raw))[number - 1]
                    self.assertEqual(physical.span(), (case['byte_start'], case['byte_end']))
                    self.assertEqual(sha(physical.group()), case['raw_sha256'])
                    result = compact.convert_story(raw, expand_body_commands=Path(path).name != 'avg_segment_report.txt')
                    segment = result['segments'][number - 1]
                    if case['accepted']:
                        self.assertEqual(segment['rule'], f"cue.{case['command']}-extended")
                        self.assertEqual(sha(canonical(segment['attributes'])), case['attrs_sha256'])
                    else:
                        self.assertEqual(segment['kind'], 'unknown')
                        self.assertEqual(segment['text'], physical.group().decode().removesuffix('\n').removesuffix('\r'))

    def test_frozen_followup_evidence(self):
        fixture = json.loads(FOLLOWUP_GOLD.read_bytes())
        self.assertEqual(fixture['source_commit'], COMMIT)
        with closing(source_connection()) as db:
            for case in fixture['cases']:
                path = case['path']
                with self.subTest(path=path, line=case['lines'][0]['line']):
                    row = db.execute('''SELECT raw_bytes, sha256, file_id FROM source_file JOIN snapshot USING(snapshot_id)
                                        WHERE path = ? AND source_commit = ?''', (path, COMMIT)).fetchone()
                    self.assertIsNotNone(row)
                    raw, digest, file_id = row
                    self.assertEqual(sha(raw), digest)
                    self.assertEqual(digest, case['file_sha256'])
                    physical = list(PHYSICAL.finditer(raw))
                    segments = compact.convert_story(raw, expand_body_commands=Path(path).name != 'avg_segment_report.txt')['segments']
                    for evidence in case['lines']:
                        number = evidence['line']
                        target = physical[number - 1]
                        segment = segments[number - 1]
                        self.assertEqual(target.span(), (evidence['byte_start'], evidence['byte_end']))
                        self.assertEqual(sha(target.group()), evidence['raw_sha256'])
                        self.assertEqual(tuple(segment[k] for k in LOCATION), (number, number, *target.span()))
                        self.assertEqual(db.execute('SELECT byte_start, byte_end FROM source_line WHERE file_id=? AND line_number=?',
                                                    (file_id, number)).fetchone(), target.span())
                        for field in ('kind', 'rule', 'attributes'):
                            if field in evidence:
                                self.assertEqual(segment[field], evidence[field], (path, number))
                        if 'attribute_keys' in evidence:
                            self.assertEqual([key.lower() for key in segment['attributes']], evidence['attribute_keys'])
                        if 'text_sha256' in evidence:
                            self.assertEqual(sha(segment['text']), evidence['text_sha256'], (path, number))
