import unittest
from unittest.mock import Mock

from lot.scene_review_web import SceneReviewWebError
from lot.speaker_editor import SpeakerEditor


class SpeakerEditorTests(unittest.TestCase):
    def test_union_uses_file_version_and_line_and_preserves_both_sources(self):
        nodes = Mock(token='local')
        node = {'id': 'mention', 'revision': 'node-revision', 'status': 'automatic', 'text': '对白', 'automatic_label': '甲',
                'person': {'selected': 'a', 'label': '甲', 'source_path': 'story.txt',
                           'options': [{'id': 'a', 'label': '甲'}]}}
        nodes.person_speakers.return_value = {('version-a', 2): node, ('version-b', 2): node}
        scene = Mock()
        scene_item = {'result_id': 'judgment', 'file_id': 'version-a', 'line': 2, 'path': 'story.txt',
                      'text': '对白', 'status': 'pending', 'person_id': None, 'proposals': [],
                      'attribution_conflict': False}
        scene.list_items.return_value = {'items': [scene_item], 'people': []}
        scene.detail.return_value = scene_item | {'inputs': []}
        editor = SpeakerEditor(nodes, scene)
        rows = editor.list_items()['items']
        self.assertEqual([(row['result_id'], row['status']) for row in rows],
                         [('version-a', 'pending'), ('version-b', 'accepted')])
        self.assertEqual(rows[0]['automatic_label'], '甲')
        self.assertEqual(editor.detail('version-a', 2)['person_node'], node)
        with self.assertRaises(SceneReviewWebError) as error:
            editor.change('version-a', 2, {'action': 'accept', 'scene_revision': 'old'})
        self.assertEqual(error.exception.status, 409)
        scene.change.assert_not_called()
        editor.change('version-a', 2, {'action': 'save'})
        nodes.change.assert_called_once_with('mention', {'action': 'save'})

    def test_batch_records_success_and_rejects_stale_rows_individually(self):
        nodes = Mock(token='local')
        nodes.person_speakers.return_value = {}
        scene = Mock()
        base = {'file_id': 'version', 'path': 'story.txt', 'text': '对白', 'status': 'pending',
                'person_id': None, 'proposals': [], 'attribution_conflict': False}
        scene.list_items.return_value = {'people': [{'id': 'a', 'label': '甲'}], 'items': [
            base | {'line': 2, 'result_id': 'current'}, base | {'line': 3, 'result_id': 'current'}]}
        scene.detail.return_value = {'inputs': [{'job_id': 'window'}]}
        editor = SpeakerEditor(nodes, scene)
        target = {'file_id': 'version', 'revision': None}
        result = editor.confirm_batch({'person_id': 'a', 'reason': '连贯发言', 'items': [
            target | {'line': 2, 'scene_revision': 'current'}, target | {'line': 3, 'scene_revision': 'stale'}]})
        self.assertEqual([r['ok'] for r in result['results']], [True, False])
        scene.change.assert_called_once_with('current', 2, {'action': 'assign', 'person_id': 'a',
                                             'reason': '连贯发言', 'evidence': [{'job_id': 'window', 'line': 2}]})
