"""Direct-save UX API: persistence, precise CAS, source preservation and HTTP boundary."""
from copy import deepcopy
from datetime import datetime, timezone
import http.client
import json
import threading
import unittest
from unittest.mock import Mock, patch

import test_compact_samples as fixtures
import test_person_mapping as people
from lot import corrections, node_editor, person_mapping


class NodeEditorTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CompactSampleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db, self.root = self.fixture.db, self.fixture.root
        self.ledger = self.root / "edits.sqlite3"
        self.before = self.db.read_bytes()
        self.service = node_editor.NodeService(self.db, self.ledger)

    def nodes(self):
        return [n for g in self.service.list_nodes()["groups"] for n in g["nodes"]]

    @staticmethod
    def request(node, text="修改后的文字", **extra):
        return {"action": "save", "revision": node["revision"], "text": text, **extra}

    def test_plain_text_projection_and_direct_save_survives_restart_and_restore(self):
        nodes = self.nodes()
        primary = [n for n in nodes if not n["secondary"]]
        self.assertEqual(len(primary), 3)  # choice, dialogue, archive body
        self.assertTrue(any(n["label"] == "场景信息" for n in nodes))
        self.assertFalse(self.ledger.exists())
        dialogue = next(n for n in nodes if n["label"] == "对白")
        result = self.service.change(dialogue["id"], self.request(dialogue))
        self.assertEqual(result["message"], "已保存")
        restarted = node_editor.NodeService(self.db, self.ledger)
        current = restarted.get_node(dialogue["id"])
        self.assertEqual(current["text"], "修改后的文字")
        self.assertEqual(current["history"][0]["author"], "本地编辑者")
        restored = restarted.change(dialogue["id"], {"action": "restore", "revision": current["revision"]})["node"]
        self.assertEqual(restored["text"], dialogue["automatic_text"])
        self.assertEqual(restored["status"], "withdrawn")
        self.assertEqual(len(restored["history"]), 2)
        self.assertEqual(self.db.read_bytes(), self.before)

    def test_stale_save_is_rejected_but_other_node_does_not_invalidate_revision(self):
        first, second = [n for n in self.nodes() if n["editable"]][:2]
        self.service.change(second["id"], self.request(second, "另一节点"))
        self.service.change(first["id"], self.request(first, "第一份修改"))
        with self.assertRaises(node_editor.NodeError) as caught:
            self.service.change(first["id"], self.request(first, "过期页面的文字"))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.node["text"], "第一份修改")
        self.assertEqual(len(corrections.export_bundle(self.ledger)["records"]), 2)

    def test_lock_time_race_returns_latest_node_and_keeps_first_save(self):
        node = next(n for n in self.nodes() if n["label"] == "对白")
        append = corrections.append_record
        def interleave(db, record, *, expected_heads):
            other = deepcopy(record)
            other["record_id"] = "other-writer"
            other["changes"]["text"] = "抢先保存"
            append(db, other, expected_heads=expected_heads)
            return append(db, record, expected_heads=expected_heads)
        with patch.object(corrections, "append_record", side_effect=interleave):
            with self.assertRaises(node_editor.NodeError) as caught:
                self.service.change(node["id"], self.request(node))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.node["text"], "抢先保存")
        self.assertEqual(len(corrections.export_bundle(self.ledger)["records"]), 1)

    def test_conflict_or_changed_basis_requires_review_and_can_be_resolved(self):
        node = next(n for n in self.nodes() if n["label"] == "对白")
        target = deepcopy(self.service.descriptors[node["id"]]["target"])
        target["basis"]["code_sha256"] = "0" * 64
        record = {"record_id": "old-basis", "target": target, "action": "replace",
                  "changes": {"text": "旧版本修改"}, "supersedes": [], "author": "校对者",
                  "reason": "测试", "created_at": datetime.now(timezone.utc).isoformat()}
        corrections.import_bundle(self.ledger, {"schema_version": 1, "records": [record]})
        changed = self.service.get_node(node["id"])
        self.assertEqual(changed["status"], "needs_review")
        self.assertNotEqual(changed["text"], "旧版本修改")
        with self.assertRaises(node_editor.NodeError):
            self.service.change(node["id"], self.request(changed))
        result = self.service.change(node["id"], self.request(changed, reviewed=True))
        self.assertEqual(result["node"]["status"], "applied")

    def test_readonly_metadata_bad_requests_and_io_failure_never_claim_save(self):
        metadata = next(n for n in self.nodes() if not n["editable"])
        for request in (self.request(metadata), {"action": []}, [], {"action": "save", "revision": "中文", "text": "x"}):
            with self.assertRaises(node_editor.NodeError):
                self.service.change(metadata["id"], request)
        dialogue = next(n for n in self.nodes() if n["label"] == "对白")
        with patch.object(corrections, "append_record", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.service.change(dialogue["id"], self.request(dialogue))
        self.assertFalse(self.ledger.exists())

    def test_plain_text_save_preserves_existing_note_and_review_flag(self):
        node = next(n for n in self.nodes() if n["label"] == "对白")
        record = {"record_id": "previous-note", "target": self.service.descriptors[node["id"]]["target"],
                  "action": "replace", "changes": {"text": "旧修改", "note": "需要保留的说明", "review": "needs_review"},
                  "supersedes": [], "author": "校对者", "reason": "测试",
                  "created_at": datetime.now(timezone.utc).isoformat()}
        corrections.import_bundle(self.ledger, {"schema_version": 1, "records": [record]})
        current = self.service.get_node(node["id"])
        self.assertTrue(any("需要复核" in notice for notice in current["notices"]))
        result = self.service.change(node["id"], self.request(current))["node"]
        state = corrections.resolve(self.ledger, [record["target"]])["by_target"][node["id"]]
        self.assertEqual(state["changes"]["note"], "需要保留的说明")
        self.assertEqual(state["changes"]["review"], "needs_review")
        self.assertTrue(any("需要复核" in notice for notice in result["notices"]))

    def start_http(self, *, scene=None):
        server = node_editor.make_server(self.service, 0, scene=scene)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def cleanup():
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.addCleanup(cleanup)
        return server

    def http(self, server, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def test_http_save_errors_host_origin_and_csrf(self):
        server = self.start_http()
        status, raw, headers = self.http(server, "GET", "/api/nodes")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        dto = json.loads(raw)
        node = next(n for g in dto["groups"] for n in g["nodes"] if n["label"] == "对白")
        path = "/api/nodes/" + node["id"]
        body = json.dumps(self.request(node), ensure_ascii=False).encode()
        safe = {"Content-Type": "application/json", "X-CSRF-Token": dto["csrf_token"]}
        self.assertEqual(self.http(server, "POST", path, body)[0], 403)
        for additional in ({"Origin": "http://other.example"}, {"Host": "other.example"}):
            self.assertEqual(self.http(server, "POST", path, body, {**safe, **additional})[0], 403)
        self.assertEqual(self.http(server, "POST", path, b"broken", safe)[0], 400)
        status, raw, _ = self.http(server, "POST", path, body, safe)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["node"]["text"], "修改后的文字")
        self.assertEqual(self.http(server, "POST", path, body, safe)[0], 409)
        fresh = self.service.get_node(node["id"])
        with patch.object(corrections, "append_record", side_effect=OSError("disk unavailable")):
            failed, payload, _ = self.http(server, "POST", path, json.dumps(self.request(fresh)).encode(), safe)
        self.assertEqual(failed, 500)
        self.assertIn("无法保存", json.loads(payload)["message"])
        self.assertEqual(self.db.read_bytes(), self.before)

    def test_scene_http_routes_share_the_protected_write_boundary(self):
        scene = Mock()
        scene.list_items.return_value = {"configured": True, "items": []}
        scene.detail.return_value = {"status": "pending"}
        scene.change.return_value = {"status": "accepted"}
        server = self.start_http(scene=scene)
        path = "/api/scene-review/result_1/3"
        self.assertEqual(json.loads(self.http(server, "GET", "/api/scene-review")[1]),
                         {"configured": True, "items": []})
        self.assertEqual(json.loads(self.http(server, "GET", path)[1]), {"status": "pending"})
        scene.detail.assert_called_once_with("result_1", 3)
        body = json.dumps({"action": "assign"}).encode()
        safe = {"Content-Type": "application/json", "X-CSRF-Token": self.service.token}
        self.assertEqual(self.http(server, "POST", path, body)[0], 403)
        self.assertEqual(self.http(server, "POST", path, body, {**safe, "Origin": "http://other.example"})[0], 403)
        scene.change.assert_not_called()
        self.assertEqual(json.loads(self.http(server, "POST", path, body, safe)[1]), {"status": "accepted"})
        scene.change.assert_called_once_with("result_1", 3, {"action": "assign"})
        scene.change.side_effect = node_editor.SceneReviewWebError(409, "已有复核决定")
        self.assertEqual(self.http(server, "POST", path, body, safe)[0], 409)


class PersonEditorTests(unittest.TestCase):
    def setUp(self):
        self.fixture = people.PersonMappingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db, self.ledger = self.fixture.db, self.fixture.ledger
        self.before = self.db.read_bytes()
        self.sample = self.fixture.sample
        self.service = self.start_service()

    def start_service(self):
        with patch.object(node_editor.compact_samples, 'build'), patch.object(
                node_editor.correction_report, 'describe_targets', return_value=[]):
            return node_editor.NodeService(self.db, self.ledger, person_sample=self.sample)

    def nodes(self):
        group = next(g for g in self.service.list_nodes()['groups'] if g['id'] == 'people_story')
        return {n['person']['line']: n for n in group['nodes']}

    @staticmethod
    def request(node, person_id=person_mapping.UNRESOLVED, note='依照前后对话'):
        return {'action': 'save', 'revision': node['revision'], 'person_id': person_id, 'note': note}

    def test_scoped_save_reopen_and_restore(self):
        nodes = self.nodes()
        first, second = nodes[1], nodes[2]
        self.assertEqual((first['text'], first['person']['label'], second['person']['label']), ('甲', '甲', '乙'))
        self.assertEqual(first['person']['context'][0], {'line': 1, 'text': '[name="同名"]甲\r\n'})
        changed = self.service.change(first['id'], self.request(first))['node']
        self.assertEqual((changed['person']['label'], changed['status']), ('待确认', 'applied'))
        current = self.nodes()
        self.assertEqual({k: v for k, v in current.items() if k != 1}, {k: v for k, v in nodes.items() if k != 1})
        state = corrections.report_status(self.ledger)['reports'][0]
        self.assertEqual(state['stale_scopes'], ['person_' + first['id']])
        record = corrections.export_bundle(self.ledger)['records'][0]
        self.assertEqual(json.loads(record['changes']['note']), [people.ref('story', 1, 5)])
        self.assertEqual(record['reason'], '依照前后对话')
        self.service = self.start_service()
        self.assertEqual(self.service.get_node(first['id']), changed)
        restored = self.service.change(first['id'], {'action': 'restore', 'revision': changed['revision']})['node']
        self.assertEqual((restored['person']['label'], restored['status'], len(restored['history'])), ('甲', 'withdrawn', 2))
        self.assertEqual(self.db.read_bytes(), self.before)

    def test_invalid_assignment_and_stale_request(self):
        nodes = self.nodes()
        first, placeholder = nodes[1], nodes[5]
        for node, request in [(first, self.request(first, note='  ')),
                              (first, self.request(first, person_id='未知ID')),
                              (placeholder, self.request(placeholder, person_id=people.FIRST)),
                              (first, {**self.request(first), 'text': '不应写入正文'})]:
            with self.assertRaises(node_editor.NodeError) as caught:
                self.service.change(node['id'], request)
            self.assertEqual(caught.exception.status, 400)
        self.assertEqual(corrections.export_bundle(self.ledger)['records'], [])
        latest = self.service.change(first['id'], self.request(first, people.SECOND))['node']
        with self.assertRaises(node_editor.NodeError) as caught:
            self.service.change(first['id'], self.request(first))
        self.assertEqual((caught.exception.status, caught.exception.node), (409, latest))
        self.assertEqual(len(corrections.export_bundle(self.ledger)['records']), 1)


if __name__ == "__main__":
    unittest.main()
