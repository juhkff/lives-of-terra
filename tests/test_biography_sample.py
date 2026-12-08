import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from lot import biography_sample, person_mapping


ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'data/records/raw.sqlite3'
FIXTURES = ROOT / 'tests/fixtures'


@unittest.skipUnless(DB.is_file(), '缺少固定原文库')
class BiographySampleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / 'person.sqlite3'
        self.people = json.loads((FIXTURES / 'person_expansion.json').read_bytes())['manifest']
        self.draft = json.loads((FIXTURES / 'w_biography.json').read_bytes())

    def test_five_sentences_have_exact_source_links(self):
        report = biography_sample.build(DB, self.ledger, self.people, self.draft)
        self.assertFalse(self.ledger.exists())
        links = biography_sample.render(report)
        self.assertEqual(len(report['sentences']), 5)
        for anchor in ('#L56449', '#L56464', '#L283-L294', '#L312-L316'):
            self.assertIn(anchor + '"', links)
        for sentence in report['sentences']:
            for ref in sentence['evidence']:
                self.assertEqual(len(ref['sha256']), 64)
                self.assertGreater(ref['byte_end'], ref['byte_start'])

    def test_revision_marks_only_its_dependent_sentence(self):
        person_mapping.register(DB, self.ledger, self.people)
        report = biography_sample.build(DB, self.ledger, self.people, self.draft)
        before = biography_sample.review(DB, self.ledger, self.people, report)
        self.assertTrue(all(row['status'] == 'current' for row in before['sentences']))
        mention, = report['sentences'][3]['mentions']
        person_mapping.revise(DB, self.ledger, self.people, mention['target_id'], revision=mention['revision'],
                               author='隔离验收', reason='演练待确认', action='replace', evidence=[{
                                   'file_id': mention['file_id'], 'line_start': 312, 'line_end': 316}])
        status = biography_sample.review(DB, self.ledger, self.people, report)
        pending = [row for row in status['sentences'] if row['status'] == 'needs_review']
        self.assertEqual(pending, [{'sentence_id': 'w-04', 'status': 'needs_review',
                                    'changed_mentions': [mention['target_id']]}])
        html = biography_sample.render(report, status)
        self.assertEqual(html.count('<strong class="review-badge">需要复查</strong>'), 1)
        self.assertEqual(html.count('<details class="sentence needs-review">'), 1)
        with self.assertRaisesRegex(ValueError, '人物归属待复查'):
            biography_sample.build(DB, self.ledger, self.people, self.draft)
