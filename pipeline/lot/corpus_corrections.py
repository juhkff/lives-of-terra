"""Read-only review of correction heads against explicitly assessed complete scopes.

This lists missing scopes/targets that resolve() alone cannot discover. It does
not register a new report or mutate historical dependency status. Callers must
supply the complete current target set for every scope they say they assessed;
a scope intentionally absent from that set means it has been removed.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from . import corrections


def review(db: str | Path, targets: Sequence[dict], *, assessed_scopes: Sequence[str]) -> dict:
    if isinstance(assessed_scopes, (str, bytes)) or not isinstance(assessed_scopes, Sequence):
        raise ValueError("assessed_scopes 必须为完整检查范围列表")
    if any(not isinstance(scope, str) or not scope.strip() for scope in assessed_scopes):
        raise ValueError("检查范围必须为非空字符串")
    assessed = set(assessed_scopes)
    if len(assessed) != len(assessed_scopes):
        raise ValueError("检查范围不能重复")
    current_scopes = {target["scope_id"] for target in targets}
    if not current_scopes <= assessed:
        raise ValueError("当前目标存在未声明已完整检查的范围")
    state = corrections.resolve(db, targets)
    superseded = {parent for record in state["records"] for parent in record["supersedes"]}
    heads = [record for record in state["records"] if record["record_id"] not in superseded]
    entries = []
    for record in sorted(heads, key=lambda item: item["record_id"]):
        target = record["target"]
        scope, target_id = target["scope_id"], target["target_id"]
        changes = {}
        if scope not in assessed:
            status = "outside_assessment"
        elif scope not in current_scopes:
            status = "scope_removed_needs_review"
        elif target_id not in state["by_target"]:
            status = "target_removed_needs_review"
        else:
            decision = state["by_target"][target_id]
            status = decision["status"]
            changes = decision["changes"] if status == "applied" else {}
        entries.append({"record_id": record["record_id"], "target_id": target_id,
                        "scope_id": scope, "status": status, "changes": changes,
                        "manual_review": record["changes"].get("review", "unreviewed")})
    return {"assessed_scopes": sorted(assessed), "current_targets": len(targets),
            "heads": entries, "summary": dict(sorted(Counter(e["status"] for e in entries).items())),
            "notice": "仅检查明确声明的完整范围；未检查不等于消失。待核修订不应用。此报告不修改历史依赖登记。"}
