"""Loopback-only text-node editing over the existing append-only ledger."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import sys
from urllib.parse import unquote, urlsplit
import uuid

from . import compact_samples, correction_report, corrections


class NodeError(ValueError):
    def __init__(self, status: int, message: str, node: dict | None = None):
        super().__init__(message)
        self.status, self.node = status, node


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class NodeService:
    def __init__(self, db: str | Path, ledger: str | Path, *, author: str = "本地编辑者"):
        self.db, self.ledger = Path(db).resolve(), Path(ledger).resolve()
        if self.db == self.ledger:
            raise ValueError("原文库与校正账本必须分开")
        self.author = author.strip() or "本地编辑者"
        self.token = secrets.token_urlsafe(32)
        self.descriptors = {
            d["target"]["target_id"]: d
            for d in correction_report.describe_targets(compact_samples.build(self.db))
            if d["target"]["automatic"]["kind"] != "blank"
        }

    def _state(self, descriptors: list[dict]) -> dict:
        return corrections.resolve(self.ledger, [d["target"] for d in descriptors])["by_target"]

    def _node(self, descriptor: dict, state: dict) -> dict:
        target = descriptor["target"]
        automatic = target["automatic"]
        applied = state["status"] == "applied"
        text = state["changes"].get("text", automatic["text"]) if applied else automatic["text"]
        notices = []
        if state["status"] == "conflict":
            notices.append("这段文字存在不同修改，请查看原文和修改记录后再决定。")
        elif state["status"] == "needs_review":
            notices.append("这段内容已更新，请核对原文与已有修改后再保存。")
        if applied and state["changes"].get("review") == "needs_review":
            notices.append("这段修改已标记为需要复核，尚不能作为已确认内容。")
        if descriptor.get("warnings"):
            notices.append("这段场景内容还需要核对，原文已完整保留。")
        kind = automatic["kind"]
        history = [{"author": r["author"], "created_at": r["created_at"], "action": r["action"],
                    "text": r["changes"].get("text", r["target"]["automatic"]["text"]),
                    "note": r["changes"].get("note", r["reason"])} for r in sorted(
                        state["history"], key=lambda r: (datetime.fromisoformat(r["created_at"]), r["record_id"]))]
        return {"id": target["target_id"], "group_id": target["scope_id"], "text": text,
                "automatic_text": automatic["text"], "source_text": descriptor["source_raw"],
                "label": {"dialogue": "对白", "text": "正文", "choice": "选项"}.get(kind, "场景信息"),
                "status": state["status"], "revision": _digest([target, sorted(state["heads"])]),
                "secondary": kind not in {"dialogue", "text", "choice"},
                "editable": target["editable"]["text"], "notices": notices, "history": history}

    def list_nodes(self) -> dict:
        descriptors = list(self.descriptors.values())
        states = self._state(descriptors)
        groups = {}
        titles = {
            "主线：选项与共同条件标记": "主线剧情",
            "活动：对白与演出": "活动剧情",
            "密录：无署名文字、未知显示名与音效": "干员密录",
            "阿米娅：基础档案版本一": "阿米娅 · 档案（一）",
            "阿米娅：同标题的另一 patch": "阿米娅 · 档案（二）",
            "阿米娅：PATCH 解锁条件": "阿米娅 · 档案（三）",
            "凯尔希：解锁条件与显示条件": "凯尔希 · 档案",
            "德克萨斯：新表语音及完整条件": "德克萨斯 · 语音（一）",
            "德克萨斯：旧表语音及完整条件": "德克萨斯 · 语音（二）",
        }
        for descriptor in descriptors:
            target = descriptor["target"]
            group = groups.setdefault(target["scope_id"], {"id": target["scope_id"],
                                      "title": titles.get(descriptor["sample_label"], descriptor["sample_label"]),
                                      "nodes": []})
            group["nodes"].append(self._node(descriptor, states[target["target_id"]]))
        return {"title": "文本校正", "groups": list(groups.values()),
                "csrf_token": self.token, "author": self.author}

    def get_node(self, node_id: str) -> dict:
        descriptor = self.descriptors.get(node_id)
        if descriptor is None:
            raise NodeError(404, "未找到这段内容，请刷新页面。")
        return self._node(descriptor, self._state([descriptor])[node_id])

    def change(self, node_id: str, request: dict) -> dict:
        descriptor = self.descriptors.get(node_id)
        if descriptor is None:
            raise NodeError(404, "未找到这段内容，请刷新页面。")
        allowed = {"action", "revision", "text", "author", "note", "reviewed"}
        if (not isinstance(request, dict) or set(request) - allowed
                or request.get("action") not in ("save", "restore")
                or not isinstance(request.get("revision"), str)
                or not isinstance(request.get("reviewed", False), bool)):
            raise NodeError(400, "保存内容不完整，请保留输入并刷新页面。")
        for key in ("author", "note"):
            if key in request and not isinstance(request[key], str):
                raise NodeError(400, "修改人和说明必须是文字。")
        if request["action"] == "save" and not isinstance(request.get("text"), str):
            raise NodeError(400, "请输入要保存的文字。")
        target = descriptor["target"]
        if not target["editable"]["text"]:
            raise NodeError(400, "这项来源信息仅供查看，不能改写。")
        state = self._state([descriptor])[node_id]
        node = self._node(descriptor, state)
        if not secrets.compare_digest(node["revision"].encode(), request["revision"].encode()):
            raise NodeError(409, "这段文字已有新修改。你的输入已保留，请先查看最新内容。", node)
        if state["status"] in {"conflict", "needs_review"} and not request.get("reviewed", False):
            raise NodeError(409, "请先核对原文和已有修改，再确认保存。", node)
        if request["action"] == "restore" and state["status"] in {"automatic", "withdrawn"}:
            return {"node": node, "message": "当前已是原文"}
        changes = deepcopy(state["changes"]) if state["status"] == "applied" else {}
        if request["action"] == "save":
            changes["text"] = request["text"]
            if "note" in request:
                changes["note"] = request["note"]
        else:
            changes = {}
        record = {"record_id": "node_" + uuid.uuid4().hex, "target": target,
                  "action": "replace" if request["action"] == "save" else "retract",
                  "changes": changes, "supersedes": state["heads"],
                  "author": request.get("author", "").strip() or self.author,
                  "reason": "节点文字校正" if request["action"] == "save" else "恢复原始内容",
                  "created_at": datetime.now(timezone.utc).isoformat()}
        try:
            corrections.append_record(self.ledger, record, expected_heads=state["heads"])
        except corrections.StaleNodeError:
            raise NodeError(409, "这段文字刚刚有了新修改。你的输入已保留，请先查看最新内容。",
                            self.get_node(node_id)) from None
        return {"node": self.get_node(node_id),
                "message": "已保存" if request["action"] == "save" else "已恢复原文"}


def make_server(service: NodeService, port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _reply(self, status: int, payload, *, html: bool = False):
            raw = (payload if html else json.dumps(payload, ensure_ascii=False)).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(raw)

        def _host_ok(self) -> bool:
            return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}",
                                                f"localhost:{self.server.server_port}"}

        def do_GET(self):
            if not self._host_ok():
                return self._reply(403, {"message": "请通过本机地址打开编辑页。"})
            path = urlsplit(self.path).path
            try:
                if path == "/":
                    from .node_editor_ui import render_page
                    return self._reply(200, render_page(), html=True)
                if path == "/api/nodes":
                    return self._reply(200, service.list_nodes())
                return self._reply(404, {"message": "未找到此页面。"})
            except (OSError, sqlite3.Error, ValueError):
                return self._reply(500, {"message": "暂时无法读取内容，请稍后重试。"})

        def do_POST(self):
            if not self._host_ok():
                return self._reply(403, {"message": "请通过本机地址保存。"})
            origin = self.headers.get("Origin")
            if ((origin is not None and origin != "http://" + self.headers["Host"])
                    or not secrets.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), service.token.encode())):
                return self._reply(403, {"message": "页面已失效，请刷新后再保存；先复制保留你的输入。"})
            path = unquote(urlsplit(self.path).path)
            if not path.startswith("/api/nodes/") or "/" in path[len("/api/nodes/"):]:
                return self._reply(404, {"message": "未找到这段内容。"})
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if length < 0 or length > 2_000_000:
                    raise NodeError(400, "这次内容过长或不完整，请分段保存。")
                if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                    raise NodeError(400, "保存格式不正确，请保留输入并刷新页面。")
                try:
                    request = json.loads(self.rfile.read(length))
                except (ValueError, UnicodeError):
                    raise NodeError(400, "保存内容无法读取，请保留输入后重试。") from None
                result = service.change(path[len("/api/nodes/"):], request)
                self._reply(200, result)
            except NodeError as exc:
                self._reply(exc.status, {"message": str(exc), **({"node": exc.node} if exc.node else {})})
            except (OSError, sqlite3.Error, ValueError):
                self._reply(500, {"message": "暂时无法保存，你的输入仍在页面中，请稍后重试。"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本机文本节点校正页：点击文字、编辑并直接保存")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--author", default="本地编辑者")
    parser.add_argument("--ready-file", type=Path)
    args = parser.parse_args(argv)
    try:
        service = NodeService(args.db, args.ledger, author=args.author)
        with make_server(service, args.port) as server:
            info = {"url": f"http://127.0.0.1:{server.server_port}", "nodes": len(service.descriptors)}
            if args.ready_file:
                args.ready_file.parent.mkdir(parents=True, exist_ok=True)
                with args.ready_file.open("x", encoding="utf-8") as stream:
                    json.dump(info, stream, ensure_ascii=False, indent=2)
            print(json.dumps(info, ensure_ascii=False), flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
