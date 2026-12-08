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

from . import compact, compact_samples, correction_report, corrections, person_mapping, raw
from .scene_review_web import SceneReviewService, SceneReviewWebError


class NodeError(ValueError):
    def __init__(self, status: int, message: str, node: dict | None = None):
        super().__init__(message)
        self.status, self.node = status, node


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class NodeService:
    def __init__(self, db: str | Path, ledger: str | Path, *, author: str = "本地编辑者",
                 person_sample: dict | None = None, person_ledger: str | Path | None = None):
        self.db, self.ledger = Path(db).resolve(), Path(ledger).resolve()
        self.person_ledger = Path(person_ledger).resolve() if person_ledger is not None else self.ledger
        if self.db in {self.ledger, self.person_ledger}:
            raise ValueError("原文库与校正账本必须分开")
        self.author = author.strip() or "本地编辑者"
        self.token = secrets.token_urlsafe(32)
        self.descriptors = {
            d["target"]["target_id"]: d
            for d in correction_report.describe_targets(compact_samples.build(self.db))
            if d["target"]["automatic"]["kind"] != "blank"
        }
        self.person_sample = deepcopy(person_sample)
        self.person_context = {}
        if self.person_sample is not None:
            report = person_mapping.build(self.db, self.person_ledger, self.person_sample)
            for entry in report['mentions']:
                target = entry['target']
                source = target['source']
                line = source['line_start']
                context = raw.query_lines(self.db, source['file_id'], max(1, line - 4), line + 4)
                self.person_context[target['target_id']] = context['lines']
            person_mapping.register(self.db, self.person_ledger, self.person_sample)

    @staticmethod
    def _person_label(person_id: str | None, names: dict) -> str:
        if person_id is None or person_id == person_mapping.UNRESOLVED:
            return '待确认'
        return names.get(person_id, '历史人物')

    def _person_node(self, entry: dict, names: dict) -> dict:
        target = entry['target']
        node_id, source = target['target_id'], target['source']
        line = source['line_start']
        context = self.person_context[node_id]
        original = next(row['text'] for row in context if row['line_number'] == line)
        content = original.rstrip('\r\n')
        kind, body, *_ = compact._convert_line(content.lstrip('\ufeff') if line == 1 else content)
        text = body if kind == 'dialogue' else content
        status = entry['correction_status']
        notices = ['这处归属需要复查，请查看前后文和修改记录。'] if status in {'conflict', 'needs_review'} else []
        label = lambda pid: self._person_label(pid, names)
        history = [{'author': r['author'], 'created_at': r['created_at'], 'action': r['action'],
                    'text': label(r['changes'].get('kind')), 'note': r['reason']}
                   for r in sorted(entry['history'], key=lambda r: (datetime.fromisoformat(r['created_at']), r['record_id']))]
        return {'id': node_id, 'group_id': 'people_' + source['file_id'], 'text': text,
                'automatic_text': original, 'source_text': None, 'label': target['automatic']['text'],
                'status': status, 'revision': entry['revision'], 'secondary': False, 'editable': True,
                'notices': notices, 'history': history,
                'person': {'selected': entry['person_id'] or person_mapping.UNRESOLVED,
                           'label': label(entry['person_id']), 'source_path': source['path'], 'line': line,
                           'options': [{'id': pid, 'label': label(pid)} for pid in target['editable']['kind']],
                           'context': [{'line': row['line_number'], 'text': row['text']} for row in context]}}

    def _person_report(self) -> tuple[dict, dict]:
        report = person_mapping.build(self.db, self.person_ledger, self.person_sample)
        return report, {item['person_id']: item['label'] for item in report['people']}

    def confirmed_speakers(self) -> dict[tuple[str, int], dict]:
        if self.person_sample is None:
            return {}
        report, names = self._person_report()
        confirmed = {}
        for entry in report['mentions']:
            person_id = entry['person_id']
            if entry['correction_status'] == 'applied' and person_id is not None:
                source = entry['target']['source']
                confirmed[source['file_id'], source['line_start']] = {
                    'person_id': person_id, 'label': names[person_id],
                }
        return confirmed

    def person_speakers(self) -> dict[tuple[str, int], dict]:
        if self.person_sample is None:
            return {}
        report, names = self._person_report()
        speakers = {}
        for entry in report['mentions']:
            target = entry['target']
            source = target['source']
            node = self._person_node(entry, names)
            speakers[source['file_id'], source['line_start']] = node | {
                'automatic_label': names.get(target['automatic']['kind']),
                'file_sha256': source['file_sha256'],
            }
        return speakers

    def _change_person(self, node_id: str, request: dict) -> dict:
        if (not isinstance(request, dict) or set(request) - {'action', 'revision', 'author', 'reviewed', 'person_id', 'note'}
                or request.get('action') not in ('save', 'restore') or not isinstance(request.get('revision'), str)
                or not isinstance(request.get('author', ''), str) or not isinstance(request.get('reviewed', False), bool)):
            raise NodeError(400, '归属操作不完整，请重新检查。')
        report, names = self._person_report()
        entry = next(item for item in report['mentions'] if item['target']['target_id'] == node_id)
        node = self._person_node(entry, names)
        if (request['revision'] != node['revision'] or
                (node['status'] in {'conflict', 'needs_review'} and not request.get('reviewed'))):
            raise NodeError(409, '请先核对这处署名的最新归属。你的输入已保留。', node)
        if request['action'] == 'restore':
            if 'person_id' in request or 'note' in request:
                raise NodeError(400, '撤回只恢复自动归属。')
            if node['status'] in {'automatic', 'withdrawn'}:
                return {'node': node, 'message': '当前已是自动归属'}
            kwargs = {'action': 'retract', 'reason': '恢复自动归属'}
        else:
            pid, reason = request.get('person_id'), request.get('note')
            if not isinstance(pid, str) or pid not in entry['target']['editable']['kind']:
                raise NodeError(400, '请选择样本里的人物，或标为待确认。')
            if not isinstance(reason, str) or not reason.strip():
                raise NodeError(400, '请写下判断依据。')
            context = self.person_context[node_id]
            source = entry['target']['source']
            kwargs = {'action': 'replace', 'reason': reason.strip(), 'person_id': pid,
                      'evidence': [{'file_id': source['file_id'], 'line_start': context[0]['line_number'],
                                    'line_end': context[-1]['line_number']}]}
        try:
            person_mapping.revise(self.db, self.person_ledger, self.person_sample, node_id,
                                  revision=node['revision'], author=request.get('author', '').strip() or self.author,
                                  **kwargs)
        except corrections.StaleNodeError:
            raise NodeError(409, '归属或样本刚刚有变化。请核对最新内容，若样本已更新请重新打开服务。',
                            self.get_node(node_id)) from None
        return {'node': self.get_node(node_id), 'message': '已保存归属' if request['action'] == 'save' else '已恢复自动归属'}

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
                                      "module": "story",
                                      "title": titles.get(descriptor["sample_label"], descriptor["sample_label"]),
                                      "nodes": []})
            group["nodes"].append(self._node(descriptor, states[target["target_id"]]))
        if self.person_sample is not None:
            report, names = self._person_report()
            for entry in report['mentions']:
                node = self._person_node(entry, names)
                title = '认人 · ' + Path(node['person']['source_path']).stem
                group = groups.setdefault(node['group_id'], {'id': node['group_id'], 'module': 'people',
                                                            'title': title, 'nodes': []})
                group['nodes'].append(node)
        return {"title": "方舟人物列传 · 校正台", "groups": list(groups.values()),
                "csrf_token": self.token, "author": self.author}

    def get_node(self, node_id: str) -> dict:
        if node_id in self.person_context:
            report, names = self._person_report()
            return self._person_node(next(item for item in report['mentions']
                                          if item['target']['target_id'] == node_id), names)
        descriptor = self.descriptors.get(node_id)
        if descriptor is None:
            raise NodeError(404, "未找到这段内容，请刷新页面。")
        return self._node(descriptor, self._state([descriptor])[node_id])

    def change(self, node_id: str, request: dict) -> dict:
        if node_id in self.person_context:
            return self._change_person(node_id, request)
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


def make_server(service: NodeService, port: int = 8765, *, scene: SceneReviewService | None = None) -> ThreadingHTTPServer:
    from threading import Lock
    from .speaker_editor import SpeakerEditor

    write_lock = Lock()
    speakers = SpeakerEditor(service, scene)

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

        def _speaker_target(self, path: str, route: str) -> tuple[str, int] | None:
            parts = path.split("/")
            if (len(parts) == 5 and parts[1:3] == ["api", route] and parts[3]
                    and parts[4].isascii() and parts[4].isdigit() and len(parts[4]) <= 9):
                return parts[3], int(parts[4])
            return None

        def do_GET(self):
            if not self._host_ok():
                return self._reply(403, {"message": "请通过本机地址打开编辑页。"})
            url = urlsplit(self.path)
            path = url.path
            try:
                if path == "/":
                    from .node_editor_ui import render_page
                    return self._reply(200, render_page(), html=True)
                if path == "/api/nodes":
                    return self._reply(200, service.list_nodes())
                if path == "/api/scene-review":
                    return self._reply(200, scene.list_items() if scene else
                                       {"configured": False, "items": [], "people": []})
                if path == "/api/speakers":
                    return self._reply(200, speakers.list_items())
                context = self._speaker_target(path, "speaker-context")
                if context is not None:
                    return self._reply(200, speakers.context(*context, url.query))
                target = self._speaker_target(path, "speakers")
                if target is not None:
                    return self._reply(200, speakers.detail(*target))
                target = self._speaker_target(path, "scene-review")
                if target is not None and scene:
                    return self._reply(200, scene.detail(*target))
                return self._reply(404, {"message": "未找到此页面。"})
            except SceneReviewWebError as exc:
                return self._reply(exc.status, {"message": str(exc)})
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
            target = self._speaker_target(path, "scene-review")
            speaker = self._speaker_target(path, "speakers")
            is_batch = path == "/api/speakers/batch"
            is_node = path.startswith("/api/nodes/") and "/" not in path[len("/api/nodes/"):]
            if not is_batch and speaker is None and not is_node and (target is None or scene is None):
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
                with write_lock:
                    if is_batch:
                        result = speakers.confirm_batch(request)
                    elif speaker is not None:
                        result = speakers.change(*speaker, request)
                    elif is_node:
                        result = service.change(path[len("/api/nodes/"):], request)
                    else:
                        result = scene.change(*target, request)
                self._reply(200, result)
            except SceneReviewWebError as exc:
                self._reply(exc.status, {"message": str(exc)})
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
    parser.add_argument("--person-sample", type=Path, help="启用人物归属样本")
    parser.add_argument("--person-ledger", type=Path, help="沿用独立的人物校正账本")
    parser.add_argument("--scene-db", type=Path, help="场景复核库")
    parser.add_argument("--scene-plan", help="场景复核对应的计划 ID")
    parser.add_argument("--scene-catalog", type=Path, help="人物名称到 ID 的 JSON 对象")
    args = parser.parse_args(argv)
    scene_args = (args.scene_db, args.scene_plan, args.scene_catalog)
    if any(scene_args) and not all(scene_args):
        parser.error("--scene-db、--scene-plan 和 --scene-catalog 须一起提供")
    try:
        sample = None
        if args.person_sample is not None:
            content = json.loads(args.person_sample.read_bytes(), object_pairs_hook=corrections._unique_object)
            sample = content.get('manifest', content) if isinstance(content, dict) else content
        if all(scene_args):
            ledger_paths = {path.resolve() for path in (args.db, args.ledger, args.person_ledger) if path is not None}
            if args.scene_db.resolve() in ledger_paths:
                raise ValueError("场景复核库须与原文库、节点校正账本分开")
            catalog = json.loads(args.scene_catalog.read_bytes(), object_pairs_hook=corrections._unique_object)
            if (not isinstance(catalog, dict) or not catalog or
                    any(not isinstance(pid, str) or not pid.strip() or not label.strip()
                        for label, pid in catalog.items()) or len(set(catalog.values())) != len(catalog)):
                raise ValueError("场景人物目录必须是名称到不同人物 ID 的非空对象")
        service = NodeService(args.db, args.ledger, author=args.author, person_sample=sample,
                              person_ledger=args.person_ledger)
        scene = (SceneReviewService(args.db, args.scene_db, args.scene_plan,
                                    {pid: label for label, pid in catalog.items()}, service.author, service.token,
                                    confirmed_speakers=service.confirmed_speakers)
                 if all(scene_args) else None)
        with make_server(service, args.port, scene=scene) as server:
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
