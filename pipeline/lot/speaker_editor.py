"""One editor view for speaker attribution, keyed by original file version and line."""

from . import raw
from .scene_review_web import SceneReviewWebError
from .person_mapping import UNRESOLVED


class SpeakerEditor:
    def __init__(self, nodes, scene):
        self.nodes = nodes
        self.scene = scene

    def context(self, file_id, anchor, direction):
        if anchor < 1 or direction not in {'before', 'after'}:
            raise SceneReviewWebError(400, '原文行号或加载方向无效。')
        start, end = (max(1, anchor - 3), anchor - 1) if direction == 'before' else (anchor + 1, anchor + 3)
        try:
            source = raw.query_lines(self.nodes.db, file_id, start, max(start, end))
        except raw.RawValidationError as exc:
            raise SceneReviewWebError(404, '找不到该版本的原文。') from exc
        if (not source['path'].startswith(raw.STORY_PREFIX) or not source['path'].endswith('.txt')
                or anchor > source['line_count']):
            raise SceneReviewWebError(404, '找不到该版本的剧情原文行。')
        return {'file_id': file_id, 'sha': source['sha256'], 'line_count': source['line_count'],
                'rows': [{'line': row['line_number'], 'text': row['text']}
                         for row in source['lines'] if row['line_number'] <= end]}

    def _sources(self):
        people = self.nodes.person_speakers()
        scene = self.scene.list_items() if self.scene else {'items': [], 'people': []}
        rows = {(item['file_id'], item['line']): item for item in scene['items']}
        return people, rows, scene['people']

    @staticmethod
    def _row(key, node, scene_item, *, detail=False):
        file_id, line = key
        item = dict(scene_item or {}, result_id=file_id, line=line)
        if node:
            person = node['person']
            if not scene_item:
                selected = person['selected'] if person['selected'] != UNRESOLVED else None
                item.update(path=person['source_path'], text=node['text'], proposals=[],
                            status='accepted' if selected else 'pending', person_id=selected,
                            person_confirmation=None, attribution_conflict=False)
                if detail:
                    item['inputs'] = [dict(job_id=file_id, path=person['source_path'], file_id=file_id,
                                           sha=node['file_sha256'], rows=person['context'])]
            if node['status'] == 'applied' and person['selected'] == UNRESOLVED:
                item.update(status='pending', person_id=None)
            item['automatic_label'] = node['automatic_label']
            if item['status'] == 'accepted':
                item['person_label'] = (item['person_confirmation']['label'] if item['person_confirmation'] else
                                        person['label'] if not scene_item else None)
                if not scene_item and node['status'] == 'applied':
                    item['person_confirmation'] = {'person_id': item['person_id'], 'label': person['label']}
            if detail:
                item['person_node'] = node
        item['scene_read'] = scene_item is not None
        if detail and scene_item:
            item['scene_revision'] = scene_item['result_id']
        return item

    def list_items(self):
        people, scenes, catalog = self._sources()
        items = [self._row(key, people.get(key), scenes.get(key)) for key in people.keys() | scenes.keys()]
        for item in items:
            key = item['result_id'], item['line']
            self._batch_options(item, people.get(key), scenes.get(key), catalog)
        return {'configured': bool(people) or self.scene is not None, 'csrf_token': self.nodes.token,
                'people': catalog, 'items': sorted(items, key=lambda item: (item['path'], item['line'], item['result_id']))}

    @staticmethod
    def _batch_options(item, node, scene, catalog):
        if (item['status'] != 'pending' or item['attribution_conflict'] or
                (node and node['status'] in {'conflict', 'needs_review'})):
            return
        options = node['person']['options'] if node else catalog
        people = [option for option in options if option['id'] != UNRESOLVED]
        if people:
            item['batch'] = {'people': people, 'revision': node['revision'] if node else None,
                             'scene_revision': scene['result_id'] if scene else None}

    def confirm_batch(self, request):
        from .node_editor import NodeError

        if not isinstance(request, dict) or set(request) != {'items', 'person_id', 'reason'}:
            raise SceneReviewWebError(400, '批量确认请求不完整。')
        items, person, reason = request['items'], request['person_id'], request['reason']
        if (not isinstance(items, list) or not 1 <= len(items) <= 40 or not isinstance(person, str)
                or not person or not isinstance(reason, str) or not reason.strip()):
            raise SceneReviewWebError(400, '请选择 1 至 40 条发言，指定说话人并填写理由。')
        targets = {}
        for item in items:
            if (not isinstance(item, dict) or set(item) != {'file_id', 'line', 'revision', 'scene_revision'}
                    or not isinstance(item['file_id'], str) or type(item['line']) is not int or item['line'] < 1):
                raise SceneReviewWebError(400, '发言地址无效。')
            key = item['file_id'], item['line']
            if key in targets:
                raise SceneReviewWebError(400, '批量选择包含重复发言。')
            targets[key] = item
        people, scenes, catalog = self._sources()
        results = []
        for key, item in targets.items():
            file_id, line = key
            node, scene = people.get(key), scenes.get(key)
            result = {'file_id': file_id, 'line': line}
            try:
                current = self._row(key, node, scene) if node or scene else None
                if (not current or current['status'] != 'pending' or current['attribution_conflict']
                        or item['revision'] != (node['revision'] if node else None)
                        or item['scene_revision'] != (scene['result_id'] if scene else None)):
                    raise SceneReviewWebError(409, '发言已更新，请核对后重试。')
                options = node['person']['options'] if node else catalog
                if person == UNRESOLVED or not any(option['id'] == person for option in options):
                    raise SceneReviewWebError(400, '此发言的人物目录不包含所选说话人。')
                if node:
                    self.nodes.change(node['id'], {'action': 'save', 'revision': node['revision'],
                                                   'person_id': person, 'note': reason.strip()})
                else:
                    detail = self.scene.detail(scene['result_id'], line)
                    self.scene.change(scene['result_id'], line, {'action': 'assign', 'person_id': person,
                                      'reason': reason.strip(), 'evidence': [{'job_id': detail['inputs'][0]['job_id'], 'line': line}]})
            except (SceneReviewWebError, NodeError) as exc:
                results.append(result | {'ok': False, 'message': str(exc)})
            else:
                results.append(result | {'ok': True})
        return {'results': results}

    def _find(self, key):
        people, scenes, catalog = self._sources()
        node, scene = people.get(key), scenes.get(key)
        if node is None and scene is None:
            raise SceneReviewWebError(404, '找不到这条发言')
        return node, scene, catalog

    def detail(self, file_id, line):
        key = file_id, line
        node, scene, catalog = self._find(key)
        if scene:
            scene = self.scene.detail(scene['result_id'], line)
        item = self._row(key, node, scene, detail=True)
        self._batch_options(item, node, scene, catalog)
        return item

    def change(self, file_id, line, request):
        if not isinstance(request, dict):
            raise SceneReviewWebError(400, '归属操作须为对象')
        node, scene, _ = self._find((file_id, line))
        action = request.get('action')
        if action in ('save', 'restore') and node:
            self.nodes.change(node['id'], request)
        elif scene and (not node or action in ('accept', 'reject')):
            if request.get('scene_revision') != scene['result_id']:
                raise SceneReviewWebError(409, '发言判读已更新，请刷新列表。')
            self.scene.change(scene['result_id'], line, {key: value for key, value in request.items()
                                                         if key != 'scene_revision'})
        else:
            raise SceneReviewWebError(400, '此发言不支持该归属操作')
        return self.detail(file_id, line)
