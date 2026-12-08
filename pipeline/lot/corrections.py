"""Append-only human corrections and observed report dependencies.

The ledger is a separate SQLite database. Revisions are an explicit DAG, never
ordered by timestamps or file order. A replacement is a complete override of the
automatic baseline, not a patch layered over previous human changes. Report
status knows the latest *registered* baseline; unseen source changes cannot be
detected until a report registers that scope again.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Iterator, Sequence


SCHEMA_VERSION = 1
APPLICATION_ID = 0x4C4F5443  # LOTC; never initialize or modify an evidence DB.
MAX_SAFE_INTEGER = 9007199254740991  # Exact JSON round trips through browser editors.
BASELINE_NOTICE = "状态仅依据各范围最近登记的基准；尚未登记的新源或规则变化无法自动感知。"


class CorrectionError(ValueError):
    """A rejected correction or failed ledger operation."""


class CorrectionValidationError(CorrectionError):
    """Invalid correction, revision graph, report registration or ledger."""


class StaleNodeError(CorrectionError):
    """The edited node's current heads differ from the expected snapshot."""


_TABLES = {
    "correction": """CREATE TABLE correction (
        record_id TEXT PRIMARY KEY NOT NULL,
        target_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        record_json TEXT NOT NULL
    )""",
    "report": """CREATE TABLE report (
        report_id TEXT PRIMARY KEY NOT NULL,
        report_json TEXT NOT NULL
    )""",
    "scope_observation": """CREATE TABLE scope_observation (
        observation_id INTEGER PRIMARY KEY,
        report_id TEXT NOT NULL REFERENCES report(report_id),
        scope_id TEXT NOT NULL,
        targets_json TEXT NOT NULL
    )""",
    "report_dependency": """CREATE TABLE report_dependency (
        report_id TEXT NOT NULL REFERENCES report(report_id),
        scope_id TEXT NOT NULL,
        state_token TEXT NOT NULL,
        PRIMARY KEY (report_id, scope_id)
    )""",
}
_KEYS = {"correction": ("record_id",), "report": ("report_id",),
         "scope_observation": ("observation_id",),
         "report_dependency": ("report_id", "scope_id")}
_OBJECTS = {name: ("table", sql) for name, sql in _TABLES.items()}
for _table, _keys in _KEYS.items():
    for _operation in ("UPDATE", "DELETE"):
        _name = f"{_table}_no_{_operation.lower()}"
        _OBJECTS[_name] = ("trigger", f"""CREATE TRIGGER {_name}
            BEFORE {_operation} ON {_table}
            BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END""")
    # DELETE triggers alone do not stop INSERT OR REPLACE when recursive
    # triggers are disabled (the SQLite default). Check keys before inserting.
    _name = f"{_table}_no_replace"
    _predicate = " AND ".join(f"{key}=NEW.{key}" for key in _keys)
    _OBJECTS[_name] = ("trigger", f"""CREATE TRIGGER {_name}
        BEFORE INSERT ON {_table}
        WHEN EXISTS (SELECT 1 FROM {_table} WHERE {_predicate})
        BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END""")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _json_value(value: Any, label: str) -> None:
    """Require lossless browser JSON: safe integers, booleans and valid UTF-8."""
    try:
        _json(value).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, OverflowError, RecursionError) as exc:
        raise CorrectionValidationError(f"{label}: 无效 JSON 值") from exc
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise CorrectionValidationError(f"{label}: JSON 对象键必须为字符串")
            _json_value(key, label)
            _json_value(child, label)
    elif isinstance(value, list):
        for child in value:
            _json_value(child, label)
    elif type(value) is float or (type(value) is int and abs(value) > MAX_SAFE_INTEGER):
        raise CorrectionValidationError(f"{label}: 数字必须为 JavaScript 安全整数")
    elif value is not None and type(value) not in (str, int, float, bool):
        raise CorrectionValidationError(f"{label}: 必须为 JSON 值")


def _text(value: Any, label: str, *, nonempty: bool = False) -> str:
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise CorrectionValidationError(f"{label}: 必须为{'非空' if nonempty else ''}字符串")
    _json_value(value, label)
    return value


def _fields(value: Any, expected: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise CorrectionValidationError(f"{label}: 字段必须恰为 {', '.join(sorted(expected))}")


def _validate_target(target: Any) -> None:
    _fields(target, {"target_id", "scope_id", "source", "basis", "automatic", "editable"}, "target")
    for key in ("target_id", "scope_id"):
        _text(target[key], f"target.{key}", nonempty=True)
    if not isinstance(target["source"], dict) or not target["source"]:
        raise CorrectionValidationError("target.source: 必须为非空定位对象")
    basis = target["basis"]
    if not isinstance(basis, dict) or not {"processor_version", "code_sha256", "value_sha256"} <= set(basis):
        raise CorrectionValidationError("target.basis: 缺少处理版本或摘要")
    _text(basis["processor_version"], "target.basis.processor_version", nonempty=True)
    for key in ("code_sha256", "value_sha256"):
        if not isinstance(basis[key], str) or not re.fullmatch(r"[0-9a-f]{64}", basis[key]):
            raise CorrectionValidationError(f"target.basis.{key}: 必须为小写 SHA256")
    _fields(target["automatic"], {"text", "kind"}, "target.automatic")
    for key in ("text", "kind"):
        _text(target["automatic"][key], f"target.automatic.{key}")
    _fields(target["editable"], {"text", "kind"}, "target.editable")
    editable = target["editable"]
    if type(editable["text"]) is not bool or not isinstance(editable["kind"], list):
        raise CorrectionValidationError("target.editable: text 必须为布尔值，kind 必须为字符串数组")
    for kind in editable["kind"]:
        _text(kind, "target.editable.kind", nonempty=True)
    if len(set(editable["kind"])) != len(editable["kind"]):
        raise CorrectionValidationError("target.editable.kind: 不允许重复分类")
    _json_value(target, "target")


def _validate_record(record: Any) -> None:
    _fields(record, {"record_id", "target", "action", "changes", "supersedes", "author",
                     "reason", "created_at"}, "record")
    _text(record["record_id"], "record_id", nonempty=True)
    _validate_target(record["target"])
    for key in ("author", "reason"):
        _text(record[key], key, nonempty=True)
    _text(record["created_at"], "created_at")
    try:
        if datetime.fromisoformat(record["created_at"]).utcoffset() is None:
            raise ValueError("missing timezone")
    except ValueError as exc:
        raise CorrectionValidationError("created_at: 必须为带时区的 ISO8601 日期时间") from exc
    if record["action"] not in ("replace", "retract"):
        raise CorrectionValidationError("action: 只支持 replace/retract")
    changes = record["changes"]
    if not isinstance(changes, dict) or set(changes) - {"text", "kind", "note", "review"}:
        raise CorrectionValidationError("changes: 只允许 text/kind/note/review")
    for key, value in changes.items():
        _text(value, f"changes.{key}")
    if "review" in changes and changes["review"] not in ("unreviewed", "needs_review"):
        raise CorrectionValidationError("changes.review: 只支持 unreviewed/needs_review")
    editable = record["target"]["editable"]
    if "text" in changes and not editable["text"]:
        raise CorrectionValidationError("changes.text: 该目标不允许编辑文字")
    if "kind" in changes and changes["kind"] not in editable["kind"]:
        raise CorrectionValidationError("changes.kind: 该目标不允许此分类")
    supersedes = record["supersedes"]
    if not isinstance(supersedes, list):
        raise CorrectionValidationError("supersedes: 必须为记录 ID 数组")
    for item in supersedes:
        _text(item, "supersedes", nonempty=True)
    if len(set(supersedes)) != len(supersedes):
        raise CorrectionValidationError("supersedes: 不允许重复引用")
    if record["action"] == "retract" and (changes or not supersedes):
        raise CorrectionValidationError("retract: changes 必须为空且必须显式 supersedes 已知记录")
    _json_value(record, "record")


def _validate_graph(records: dict[str, dict]) -> None:
    children: dict[str, list[str]] = defaultdict(list)
    pending = {}
    scopes = {}
    for record_id, record in records.items():
        target = record["target"]
        target_id, scope_id = target["target_id"], target["scope_id"]
        if target_id in scopes and scopes[target_id] != scope_id:
            raise CorrectionValidationError(f"同一 target_id 不允许跨 scope: {target_id}")
        scopes[target_id] = scope_id
        pending[record_id] = len(record["supersedes"])
        for previous in record["supersedes"]:
            if previous not in records:
                raise CorrectionValidationError(f"supersedes 引用不存在: {previous}")
            old_target = records[previous]["target"]
            if old_target["target_id"] != target_id or old_target["scope_id"] != scope_id:
                raise CorrectionValidationError(f"supersedes 不允许跨 target/scope: {previous}")
            children[previous].append(record_id)
    ready = deque(key for key, count in pending.items() if count == 0)
    visited = 0
    while ready:
        visited += 1
        for child in children[ready.popleft()]:
            pending[child] -= 1
            if pending[child] == 0:
                ready.append(child)
    if visited != len(records):
        raise CorrectionValidationError("supersedes 修订图存在环路")


def _targets(targets: Sequence[dict]) -> list[dict]:
    if not isinstance(targets, Sequence) or isinstance(targets, (str, bytes, dict)):
        raise CorrectionValidationError("targets: 必须为目标序列")
    result = []
    seen = set()
    for target in targets:
        _validate_target(target)
        if target["target_id"] in seen:
            raise CorrectionValidationError(f"targets: 重复 target_id: {target['target_id']}")
        seen.add(target["target_id"])
        result.append(json.loads(_json(target)))
    return sorted(result, key=lambda item: item["target_id"])


def _normalize_sql(sql: str) -> str:
    return " ".join(sql.split()).rstrip(";")


def _check_database(connection: sqlite3.Connection) -> None:
    if (connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise CorrectionValidationError("数据库不是受支持的人工校正账本")
    actual = {name: (kind, _normalize_sql(sql)) for kind, name, sql in connection.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    expected = {name: (kind, _normalize_sql(sql)) for name, (kind, sql) in _OBJECTS.items()}
    if actual != expected:
        raise CorrectionValidationError("校正数据库 schema 或追加保护不完整")


@contextmanager
def _connection(db: str | Path, *, write: bool = False) -> Iterator[sqlite3.Connection | None]:
    """All reads, schema checks and writes share one SQLite snapshot/lock."""
    connection = None
    try:
        path = Path(db).resolve()
        missing = not path.exists()
        if missing and not write:
            yield None
            return
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                                     uri=True, timeout=30, isolation_level=None)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if missing and write and not connection.execute(
                "SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            for _, sql in _OBJECTS.values():
                connection.execute(sql)
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        _check_database(connection)
        yield connection
        if write:
            connection.commit()
    except (sqlite3.Error, OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise CorrectionValidationError(f"校正账本操作失败: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()  # Uncommitted writes are rolled back on errors.


def _load_records(connection: sqlite3.Connection | None) -> dict[str, dict]:
    records = {}
    if connection is not None:
        for record_id, target_id, scope_id, raw in connection.execute(
                "SELECT record_id, target_id, scope_id, record_json FROM correction ORDER BY record_id"):
            record = json.loads(raw)
            _validate_record(record)
            if (record["record_id"], record["target"]["target_id"], record["target"]["scope_id"]) != (
                    record_id, target_id, scope_id):
                raise CorrectionValidationError("校正记录与索引不一致")
            records[record_id] = record
        _validate_graph(records)
    return records


def _heads(records: dict[str, dict]) -> dict[str, list[str]]:
    superseded = {old for record in records.values() for old in record["supersedes"]}
    heads: dict[str, list[str]] = defaultdict(list)
    for record_id in sorted(records):
        if record_id not in superseded:
            heads[records[record_id]["target"]["target_id"]].append(record_id)
    return heads


def _scope_heads(records: dict[str, dict], scopes: Sequence[str]) -> dict[str, list[str]]:
    heads = _heads(records)
    return {scope_id: sorted(record_id for ids in heads.values() for record_id in ids
                             if records[record_id]["target"]["scope_id"] == scope_id)
            for scope_id in sorted(scopes)}


def _scope_states(records: dict[str, dict], targets: Sequence[dict]) -> dict[str, str]:
    baselines: dict[str, list[dict]] = defaultdict(list)
    for target in targets:
        baselines[target["scope_id"]].append(target)
    scope_heads = _scope_heads(records, list(baselines))
    result = {}
    for scope_id, items in sorted(baselines.items()):
        content = {"targets": sorted(items, key=lambda item: item["target_id"]),
                   "heads": scope_heads[scope_id]}
        result[scope_id] = hashlib.sha256(_json(content).encode("utf-8")).hexdigest()
    return result


def import_bundle(db: str | Path, bundle: dict) -> dict:
    """Atomically append a closed, possibly shuffled revision DAG; replay is safe."""
    _fields(bundle, {"schema_version", "records"}, "bundle")
    if type(bundle["schema_version"]) is not int or bundle["schema_version"] != SCHEMA_VERSION:
        raise CorrectionValidationError("bundle.schema_version: 必须为 1")
    if not isinstance(bundle["records"], list):
        raise CorrectionValidationError("bundle.records: 必须为数组")
    incoming = {}
    for record in bundle["records"]:
        _validate_record(record)
        record_id = record["record_id"]
        if record_id in incoming and _json(incoming[record_id]) != _json(record):
            raise CorrectionValidationError(f"重复 record_id 内容不同: {record_id}")
        incoming[record_id] = json.loads(_json(record))
    # A rejected first batch must not leave an empty, unusable SQLite file.
    # The authoritative graph check still runs again under the write lock.
    if not Path(db).exists():
        _validate_graph(incoming)
    with _connection(db, write=True) as connection:
        stored = _load_records(connection)
        for record_id, record in incoming.items():
            if record_id in stored and _json(stored[record_id]) != _json(record):
                raise CorrectionValidationError(f"重复 record_id 内容不同: {record_id}")
        combined = {**stored, **incoming}
        _validate_graph(combined)
        added = sorted(set(incoming) - set(stored))
        for record_id in added:
            record = incoming[record_id]
            connection.execute("INSERT INTO correction VALUES (?, ?, ?, ?)", (
                record_id, record["target"]["target_id"], record["target"]["scope_id"], _json(record)))
        return {"inserted": len(added), "unchanged": len(incoming) - len(added),
                "total": len(combined), "record_ids": sorted(incoming)}


def append_record(db: str | Path, record: dict, *, expected_heads: Sequence[str],
                  require_registered_target: bool = False) -> dict:
    """Append one node revision only if its exact head set is still current.

    ``supersedes`` must contain exactly ``expected_heads`` (order is irrelevant).
    The check and append share a BEGIN IMMEDIATE transaction, including against
    other processes. Other nodes in the same scope do not affect the check.
    An opted-in caller also requires the target from the latest registered scope.

    Unlike bundle import, replaying a successful save with its original heads
    raises StaleNodeError: those heads have already changed, even when the record
    ID and content are identical. A stale retry must never claim a current save.
    """
    _validate_record(record)
    record = json.loads(_json(record))
    if not isinstance(expected_heads, Sequence) or isinstance(expected_heads, (str, bytes, dict)):
        raise CorrectionValidationError("expected_heads: 必须为记录 ID 序列")
    expected = [_text(item, "expected_heads", nonempty=True) for item in expected_heads]
    if len(set(expected)) != len(expected):
        raise CorrectionValidationError("expected_heads: 不允许重复引用")
    if set(record["supersedes"]) != set(expected):
        raise CorrectionValidationError("supersedes: 必须恰好继承 expected_heads 的全部记录")
    record_id = record["record_id"]
    incoming = {record_id: record}
    if not Path(db).exists():
        if require_registered_target:
            raise StaleNodeError("请先登记当前人物样本")
        # Match import_bundle: a rejected initial graph must not leave an empty
        # SQLite file that subsequent calls would mistake for a ledger.
        _validate_graph(incoming)
    with _connection(db, write=True) as connection:
        stored = _load_records(connection)
        if record_id in stored and _json(stored[record_id]) != _json(record):
            raise CorrectionValidationError(f"重复 record_id 内容不同: {record_id}")
        combined = {**stored, **incoming}
        _validate_graph(combined)
        target = record["target"]
        if require_registered_target:
            registered = next((item for item in _registered_targets(connection)
                               if item['target_id'] == target['target_id']), None)
            if registered != target:
                raise StaleNodeError("目标基准已改变或尚未登记，请重新核对样本")
        current = {head for head in _heads(stored).get(target["target_id"], [])
                   if stored[head]["target"]["scope_id"] == target["scope_id"]}
        if current != set(expected):
            raise StaleNodeError("此节点已被修改；请重新读取当前内容后再保存")
        added = record_id not in stored
        if added:
            connection.execute("INSERT INTO correction VALUES (?, ?, ?, ?)", (
                record_id, target["target_id"], target["scope_id"], _json(record)))
        return {"inserted": int(added), "unchanged": int(not added),
                "total": len(combined), "record_ids": [record_id]}


def export_bundle(db: str | Path) -> dict:
    """Export every historical record, including conflicts and withdrawals."""
    with _connection(db) as connection:
        records = _load_records(connection)
        return {"schema_version": SCHEMA_VERSION, "records": [records[key] for key in sorted(records)]}


def resolve(db: str | Path, targets: Sequence[dict]) -> dict:
    """Resolve against exact current targets without writing or creating a DB."""
    targets = _targets(targets)
    with _connection(db) as connection:
        records = _load_records(connection)
        heads = _heads(records)
        histories: dict[str, list[dict]] = defaultdict(list)
        for record_id in sorted(records):
            record = records[record_id]
            histories[record["target"]["target_id"]].append(record)
        by_target = {}
        for target in targets:
            target_id = target["target_id"]
            current = heads.get(target_id, [])
            entry = {"status": "automatic", "changes": {}, "heads": current,
                     "history": histories.get(target_id, []), "issues": []}
            if len(current) > 1:
                entry["status"] = "conflict"
                entry["issues"].append("multiple_heads")
            elif current:
                head = records[current[0]]
                if _json(head["target"]) != _json(target):
                    entry["status"] = "needs_review"
                    entry["issues"].append("target_mismatch")
                elif head["action"] == "retract":
                    entry["status"] = "withdrawn"
                else:
                    entry["status"] = "applied"
                    entry["changes"] = head["changes"]
            by_target[target_id] = entry
        known_scopes = {target["scope_id"] for target in targets}
        orphans = [record for record in records.values()
                   if record["target"]["scope_id"] in known_scopes
                   and record["target"]["target_id"] not in by_target]
        return {"by_target": by_target, "orphans": orphans,
                "records": list(records.values()),
                "scope_states": _scope_states(records, targets)}


def _registered_targets(connection: sqlite3.Connection | None) -> list[dict]:
    if connection is None:
        return []
    latest = {}
    for scope_id, raw in connection.execute(
            "SELECT scope_id, targets_json FROM scope_observation ORDER BY observation_id"):
        targets = _targets(json.loads(raw))
        if not targets or any(target["scope_id"] != scope_id for target in targets):
            raise CorrectionValidationError("scope_observation 基准范围错误")
        latest[scope_id] = targets
    return [target for scope_id in sorted(latest) for target in latest[scope_id]]


def _report_entry(report: dict, states: dict[str, str]) -> dict:
    stale = sorted(scope_id for scope_id, token in report["dependencies"].items()
                   if states.get(scope_id) != token)
    return {"report_id": report["report_id"], "metadata": report["metadata"],
            "dependencies": report["dependencies"], "heads": report["heads"],
            "status": "stale" if stale else "current",
            "stale_scopes": stale}


def register_report(db: str | Path, report_id: str, targets: Sequence[dict], *,
                    metadata: dict | None = None,
                    expected_scope_states: dict | None = None) -> dict:
    """Append baselines and heads; optionally require the rendered snapshot.

    Pass the relevant ``resolve()['scope_states']`` to prevent a concurrent
    import between rendering and registration from recording unused heads.
    """
    return register_reports(db, [{"report_id": report_id, "targets": targets, "metadata": metadata}],
                            expected_scope_states=expected_scope_states)[0]


def register_reports(db: str | Path, reports: Sequence[dict], *,
                     expected_scope_states: dict | None = None) -> list[dict]:
    """Atomically register a whole output set against one correction snapshot.

    Each item has exactly ``report_id``, ``targets`` and ``metadata``. Reports
    sharing a scope must provide the same complete baseline for that scope.
    Expected tokens cover the union of the batch's scopes. Any conflict leaves
    every report, dependency and scope observation in the batch unregistered.
    """
    if not isinstance(reports, Sequence) or isinstance(reports, (str, bytes, dict)):
        raise CorrectionValidationError("reports: 必须为报告登记序列")
    normalized = []
    seen = set()
    scope_targets = {}
    for item in reports:
        _fields(item, {"report_id", "targets", "metadata"}, "report registration")
        report_id = _text(item["report_id"], "report_id", nonempty=True)
        if report_id in seen:
            raise CorrectionValidationError(f"批次中重复 report_id: {report_id}")
        seen.add(report_id)
        targets = _targets(item["targets"])
        metadata = item["metadata"]
        if metadata is not None and not isinstance(metadata, dict):
            raise CorrectionValidationError("metadata: 必须为对象或 None")
        _json_value(metadata, "metadata")
        grouped: dict[str, list[dict]] = defaultdict(list)
        for target in targets:
            grouped[target["scope_id"]].append(target)
        for scope_id, baseline in grouped.items():
            if scope_id in scope_targets and _json(scope_targets[scope_id]) != _json(baseline):
                raise CorrectionValidationError(f"同批报告的 scope 基准不一致: {scope_id}")
            scope_targets[scope_id] = baseline
        normalized.append({"report_id": report_id, "metadata": json.loads(_json(metadata)),
                           "targets": targets, "scopes": sorted(grouped)})
    union_targets = _targets([target for scope_id in sorted(scope_targets)
                              for target in scope_targets[scope_id]])
    if expected_scope_states is not None:
        if (not isinstance(expected_scope_states, dict)
                or any(not isinstance(key, str) or not isinstance(value, str)
                       for key, value in expected_scope_states.items())):
            raise CorrectionValidationError("expected_scope_states: 必须为范围到 token 的对象")
        if not Path(db).exists() and _scope_states({}, union_targets) != expected_scope_states:
            raise CorrectionValidationError("报告构建后校正状态发生变化；请重新构建后登记")
    if not normalized:
        if expected_scope_states:
            raise CorrectionValidationError("空报告批次不能绑定 scope 状态")
        return []
    with _connection(db, write=True) as connection:
        records = _load_records(connection)
        dependencies = _scope_states(records, union_targets)
        if expected_scope_states is not None and dependencies != expected_scope_states:
            raise CorrectionValidationError("报告构建后校正状态发生变化；请重新构建后登记")
        heads = _scope_heads(records, list(dependencies))
        prepared = []
        for item in normalized:
            report_id = item["report_id"]
            report = {"report_id": report_id, "metadata": item["metadata"], "targets": item["targets"],
                      "dependencies": {scope: dependencies[scope] for scope in item["scopes"]},
                      "heads": {scope: heads[scope] for scope in item["scopes"]}}
            raw = _json(report)
            old = connection.execute("SELECT report_json FROM report WHERE report_id=?", (report_id,)).fetchone()
            if old is not None and old[0] != raw:
                raise CorrectionValidationError(f"report_id 已绑定不同依赖或元数据: {report_id}")
            prepared.append((report, raw, old is None))
        # Validate every ID before appending anything; the transaction also
        # rolls back the complete batch if any later SQLite operation fails.
        for report, raw, is_new in prepared:
            if not is_new:
                continue
            report_id = report["report_id"]
            connection.execute("INSERT INTO report VALUES (?, ?)", (report_id, raw))
            for scope_id, token in report["dependencies"].items():
                connection.execute("""INSERT INTO scope_observation (report_id, scope_id, targets_json)
                    VALUES (?, ?, ?)""", (report_id, scope_id, _json(scope_targets[scope_id])))
                connection.execute("INSERT INTO report_dependency VALUES (?, ?, ?)", (report_id, scope_id, token))
        states = _scope_states(records, _registered_targets(connection))
        return [_report_entry(report, states) for report, _, _ in prepared]


def report_status(db: str | Path) -> dict:
    """Derive freshness from current heads and latest registered scope baselines."""
    with _connection(db) as connection:
        records = _load_records(connection)
        states = _scope_states(records, _registered_targets(connection))
        reports = []
        if connection is not None:
            for report_id, raw in connection.execute("SELECT report_id, report_json FROM report ORDER BY report_id"):
                report = json.loads(raw)
                dependencies = dict(connection.execute(
                    "SELECT scope_id, state_token FROM report_dependency WHERE report_id=?", (report_id,)))
                if report["report_id"] != report_id or report["dependencies"] != dependencies:
                    raise CorrectionValidationError("报告依赖与登记记录不一致")
                reports.append(_report_entry(report, states))
        return {"reports": reports, "scope_states": states, "baseline_notice": BASELINE_NOTICE}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise CorrectionValidationError(f"JSON 重复字段: {key}")
        result[key] = value
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("import", "export", "status"):
        child = subparsers.add_parser(command)
        child.add_argument("--db", required=True, type=Path)
        if command == "import":
            child.add_argument("--input", required=True, type=Path)
        elif command == "export":
            child.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "import":
            with args.input.open(encoding="utf-8") as stream:
                bundle = json.load(stream, object_pairs_hook=_unique_object)
            result = import_bundle(args.db, bundle)
        elif args.command == "export":
            bundle = export_bundle(args.db)
            content = json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(content)
            result = {"output": str(args.output), "records": len(bundle["records"])}
        else:
            result = report_status(args.db)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (CorrectionValidationError, OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
