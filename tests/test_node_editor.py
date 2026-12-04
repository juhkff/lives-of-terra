"""Direct-save UX API: persistence, precise CAS, source preservation and HTTP boundary."""
from copy import deepcopy
from datetime import datetime, timezone
import http.client
import json
import threading
import unittest
from unittest.mock import patch

import test_compact_samples as fixtures
from lot import corrections, node_editor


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

    def start_http(self):
        server = node_editor.make_server(self.service, 0)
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


if __name__ == "__main__":
    unittest.main()
