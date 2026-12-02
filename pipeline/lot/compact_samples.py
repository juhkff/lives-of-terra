"""Small, source-addressed reading drafts; no writes to the evidence database."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
from html import escape
import json
from pathlib import Path
import sqlite3
import sys

from .compact import VERSION, convert_story
from .raw import RawValidationError, _check_database
from .structured import query


COMMIT = "7e560050b03c34661db1d322d008733072352b2a"
STORIES = (
    ("主线：选项与共同条件标记", "zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt"),
    ("活动：对白与演出", "zh_CN/gamedata/story/activities/a001/level_a001_01_beg.txt"),
    ("密录：无署名文字、未知显示名与音效", "zh_CN/gamedata/story/obt/memory/story_12fce_1_1.txt"),
)
FIELDS = (
    ("阿米娅：基础档案版本一", "handbook_info_table.json", "/handbookDict/char_002_amiya/storyTextAudio/0"),
    ("阿米娅：同标题的另一 patch", "handbook_info_table.json", "/handbookDict/char_002_amiya/storyTextAudio/5"),
    ("阿米娅：PATCH 解锁条件", "handbook_info_table.json", "/handbookDict/char_002_amiya/storyTextAudio/4"),
    ("凯尔希：解锁条件与显示条件", "handbook_info_table.json", "/handbookDict/char_003_kalts/storyTextAudio/8"),
    ("德克萨斯：新表语音及完整条件", "charword_table.json", "/charWords/char_102_texas_CN_001"),
    ("德克萨斯：旧表语音及完整条件", "handbook_table.json", "/char_102_texas/infoTextAudio/0"),
)
CONTENT_KEYS = {"storyText", "voiceText", "infoText", "description"}
CONDITION_KEYS = {
    "patchIdList", "unLockType", "unLockParam", "unLockString", "showType", "showParam",
    "showString", "unlockType", "unlockParam", "lockDescription", "unLockorNot", "wordKey", "charId",
    "unLockLevel", "unLockLevelAdditive",
}
ADDRESS_KEYS = (
    "field_id", "file_id", "pointer", "parser_version", "byte_start", "byte_end", "line_start",
    "line_end", "path", "sha256", "snapshot_id", "repo", "commit", "data_version",
)
NOTICE = ("小样本阅读展示。条件引用的执行作用域尚未解释；资源标识不代表人物身份或事件判断。"
          "折叠项可展开回查。字符量只衡量展示长度，不代表 token 成本或语义抽取质量。")
KIND_LABELS = {"dialogue": "对白", "text": "无署名文字", "choice": "选项", "condition": "条件标记",
               "cue": "演出提示", "folded": "已折叠演出", "unknown": "待核原文", "blank": "空行"}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def reading_text(segment: dict) -> str:
    if "display_override" in segment:
        return segment["display_override"]
    if segment["kind"] == "dialogue":
        speaker = segment["speaker"]
        return (speaker + "：" if speaker else "【空显示名】") + segment["text"]
    return segment["text"]


def _human_markdown(item: dict) -> list[str]:
    decision = item.get("human_correction")
    if not decision:
        return []
    return ["\n人工校正记录（展示修订/注记，不等于事实审核）：\n",
            "\n".join("    " + line for line in _json(decision).split("\n"))]


def _human_html(item: dict) -> str:
    decision = item.get("human_correction")
    if not decision:
        return ""
    labels = {"applied": "人工修订/注记", "withdrawn": "已撤回，采用自动结果",
              "conflict": "校正冲突，采用自动结果", "needs_review": "旧校正待复核，采用自动结果"}
    return ('<details class="human"><summary>' + escape(labels.get(decision["status"], decision["status"]))
            + '</summary><p>人工编辑不自动成为身份归属或已审核事实。可查看自动结果、修改理由和完整历史。</p><pre>'
            + escape(_json(decision)) + '</pre></details>')


def _leaves(value: object, pointer: str):
    if isinstance(value, dict):
        for key, child in value.items():
            child_pointer = pointer + "/" + key.replace("~", "~0").replace("/", "~1")
            yield key, child, child_pointer
            yield from _leaves(child, child_pointer)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _leaves(child, pointer + "/" + str(index))


def build(db: str | Path) -> dict:
    """Read the pinned sample inventory and return a deterministic report."""
    code_hash = hashlib.sha256()
    for name in ("compact.py", "compact_samples.py"):
        code_hash.update(name.encode() + b"\0" + Path(__file__).with_name(name).read_bytes())
    report = {"version": VERSION, "code_sha256": code_hash.hexdigest(), "commit": COMMIT,
              "notice": NOTICE, "stories": [], "fields": []}
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _check_database(connection)
        connection.execute("BEGIN")
        for label, path in STORIES:
            rows = connection.execute("""
                SELECT f.file_id, f.snapshot_id, f.sha256, f.raw_bytes, s.repo, s.data_version
                FROM source_file f JOIN snapshot s USING(snapshot_id)
                WHERE f.path=? AND s.source_commit=?
            """, (path, COMMIT)).fetchall()
            if len(rows) != 1:
                raise RawValidationError(f"固定版本样本不存在或不唯一：{path}")
            file_id, snapshot_id, digest, raw, repo, data_version = rows[0]
            if hashlib.sha256(raw).hexdigest() != digest:
                raise RawValidationError(f"库存字节哈希错误：{path}")
            indexed_lines = {number: (start, end) for number, start, end in connection.execute(
                "SELECT line_number, byte_start, byte_end FROM source_line WHERE file_id=? ORDER BY line_number",
                (file_id,))}
            result = convert_story(raw)
            cursor = 0
            line = 1
            for segment in result["segments"]:
                first = indexed_lines.get(segment["line_start"])
                last = indexed_lines.get(segment["line_end"])
                if (first is None or last is None or first[0] != segment["byte_start"]
                        or last[1] != segment["byte_end"]
                        or segment["byte_start"] != cursor or segment["line_start"] != line
                        or segment["raw_text"].encode() != raw[cursor:segment["byte_end"]]):
                    raise RawValidationError(f"转换来源覆盖错误：{path}")
                cursor, line = segment["byte_end"], segment["line_end"] + 1
                segment["source"] = {"file_id": file_id, "line_start": segment["line_start"],
                                     "line_end": segment["line_end"], "byte_start": segment["byte_start"],
                                     "byte_end": segment["byte_end"]}
            if cursor != len(raw) or line != len(indexed_lines) + 1:
                raise RawValidationError(f"转换未覆盖整个文件：{path}")
            result["stats"]["body_chars"] = result["stats"]["reading_chars"]
            result["stats"]["reading_chars"] = sum(len(reading_text(s)) for s in result["segments"])
            report["stories"].append({"label": label, "source": {
                "file_id": file_id, "snapshot_id": snapshot_id, "path": path, "sha256": digest,
                "repo": repo, "commit": COMMIT, "data_version": data_version,
            }, **result})
        file_ids = {}
        for _, filename, _ in FIELDS:
            path = "zh_CN/gamedata/excel/" + filename
            rows = connection.execute("""SELECT file_id FROM source_file JOIN snapshot USING(snapshot_id)
                WHERE path=? AND source_commit=?""", (path, COMMIT)).fetchall()
            if len(rows) != 1:
                raise RawValidationError(f"固定版本字段来源不存在或不唯一：{path}")
            file_ids[filename] = rows[0][0]
    for label, filename, pointer in FIELDS:
        parent = query(db, file_ids[filename], pointer, context_lines=0)
        text_blocks, conditions, metadata = [], [], []
        for key, value, child_pointer in _leaves(parent["value"], pointer):
            is_text = key in CONTENT_KEYS and isinstance(value, str)
            is_metadata = not isinstance(value, dict) and not (
                isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value))
            if is_text or key in CONDITION_KEYS or is_metadata:
                field = query(db, file_ids[filename], child_pointer, context_lines=0)
                entry = {"key": key, "value": value, "source": {k: field[k] for k in ADDRESS_KEYS}}
                destination = text_blocks if is_text else conditions if key in CONDITION_KEYS else metadata
                destination.append(entry)
        report["fields"].append({"label": label, "source": {k: parent[k] for k in ADDRESS_KEYS},
                                 "value": parent["value"], "raw_text": parent["raw_text"],
                                 "text_blocks": text_blocks, "conditions": conditions, "metadata": metadata})
    return report


def render_markdown(report: dict) -> str:
    parts = ["# 剧情阅读稿小样本\n", report["notice"],
             f"\n转换版本：`{report['version']}`；源提交：`{report['commit']}`。\n"]
    if report.get("human_corrections"):
        parts += ["\n人工校正状态与待核项：\n",
                  "\n".join("    " + line for line in _json(report["human_corrections"]).split("\n"))]
    for story in report["stories"]:
        stats = story["stats"]
        parts += [f"\n## {story['label']}\n", f"来源：`{story['source']['path']}`\n",
                  f"原始 {stats['source_chars']} 字符 → 展示 {stats['reading_chars']} 字符；"
                  f"折叠 {stats['folded_lines']} 行，未知 {stats['unknown_lines']} 行。\n"]
        for segment in story["segments"]:
            text = reading_text(segment)
            if not text and not segment.get("human_correction"):
                continue
            # Four-space blocks preserve literal game markup and arbitrary backticks.
            parts += [f"\n原始 L{segment['line_start']}–{segment['line_end']} · {KIND_LABELS[segment['kind']]}\n",
                       "\n".join("    " + line for line in text.split("\n")) + "\n"]
            parts += _human_markdown(segment)
    for field in report["fields"]:
        parts += [f"\n## {field['label']}\n", f"来源：`{field['source']['path']}` `{field['source']['pointer']}`\n"]
        for block in field["text_blocks"]:
            parts += [f"\n字段：`{block['source']['pointer']}`\n",
                      "\n".join("    " + line for line in block.get("display_override", block["value"]).split("\n")) + "\n"]
            parts += _human_markdown(block)
        parts.append("\n原始条件与标识（保留 null/空数组，不解释为剧情时间）：\n")
        for condition in field["conditions"]:
            parts.append(f"- `{condition['key']}` = `{json.dumps(condition['value'], ensure_ascii=False)}`"
                          f" · `{condition['source']['pointer']}`")
            parts += _human_markdown(condition)
        parts.append("\n原始标题及其他元数据（不作为剧情条件）：\n")
        for item in field["metadata"]:
            parts.append(f"- `{item['key']}` = `{json.dumps(item['value'], ensure_ascii=False)}`"
                          f" · `{item['source']['pointer']}`")
            parts += _human_markdown(item)
    return "\n".join(parts)


def render_html(report: dict) -> str:
    e = escape
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>剧情阅读稿 · 小样本对照</title><style>',
             'body{font:16px/1.8 system-ui,sans-serif;color:#25303e;background:#f4f6f9;margin:0}'
             'main{max-width:1250px;margin:auto;padding:28px}h1,h2{line-height:1.35}a{color:#255b9c}'
             'nav{display:flex;flex-wrap:wrap;gap:12px}section{margin:30px 0;padding:24px;background:white;'
             'border:1px solid #dce2ea;border-radius:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;'
             'font:14px/1.75 ui-monospace,monospace;margin:8px 0}small,.meta{color:#667488;font-size:13px;'
             'overflow-wrap:anywhere}.row{display:grid;grid-template-columns:1fr 1fr;gap:20px;'
             'border-top:1px solid #eef0f4;padding:10px 0}.cue{color:#5a6681}.unknown,.condition,.choice'
             '{background:#fff6df;padding:8px;border-radius:5px}.folded{color:#768293}summary{cursor:pointer}'
             '.notice{padding:16px;background:#e8eff8;border-radius:8px}.bodytext{font:17px/1.9 system-ui,sans-serif}'
              '#showfolds:not(:checked)~.reports .folded-row:not(.has-human){display:none}'
             '@media(max-width:760px){main{padding:12px}section{padding:14px}.row{grid-template-columns:1fr}}'
             '@media print{body{background:white}section{break-before:page}details[open]{display:block}}',
             '</style><main><h1>剧情阅读稿 · 小样本对照</h1>',
             f'<p class="notice">{e(report["notice"])}</p>',
             '<p>左侧为阅读内容，右侧可展开对应的完整原文。条件标记保持显式，不假定分支已被执行。</p>',
             f'<p class="meta">{e(report["version"])} · 源提交 {e(report["commit"])}<br>'
             f'转换代码 SHA256 {e(report["code_sha256"])}</p><nav>']
    all_samples = report["stories"] + report["fields"]
    for index, sample in enumerate(all_samples):
        parts.append(f'<a href="#sample-{index}">{e(sample["label"])}</a>')
    parts.append('</nav><p>默认隐藏已折叠的播放指令；勾选后可查看其位置和完整原文。</p>'
                 '<input id="showfolds" type="checkbox"><label for="showfolds"> 显示已折叠演出</label><div class="reports">')
    if report.get("human_corrections"):
        parts.append('<details open class="notice"><summary>人工校正状态与待核项</summary><pre>'
                     + e(_json(report["human_corrections"])) + '</pre></details>')
    for index, story in enumerate(report["stories"]):
        s = story["stats"]
        change = (1 - s["reading_chars"] / s["source_chars"]) * 100 if s["source_chars"] else 0
        parts += [f'<section id="sample-{index}"><h2>{e(story["label"])}</h2>',
                  f'<p>原始 {s["source_lines"]} 行 / {s["source_chars"]:,} 字符 → 阅读内容 '
                  f'{s["reading_chars"]:,} 字符（含署名及折叠标记，减少 {change:.1f}%）；折叠 {s["folded_lines"]} 行，'
                  f'未知 {s["unknown_lines"]} 行。</p>',
                  '<p class="meta">字符量不含地址、页面布局及原文对照栏；只表示展示长度。</p>',
                  f'<details><summary>来源与版本：{e(story["source"]["path"].rsplit("/", 1)[-1])}</summary>'
                  f'<pre class="meta">{e(_json(story["source"]))}</pre></details>']
        for warning in story["warnings"]:
            parts.append(f'<p class="unknown">{e(warning)}</p>')
        for segment in story["segments"]:
            label = f'L{segment["line_start"]}–{segment["line_end"]} · {KIND_LABELS[segment["kind"]]}'
            text = e(reading_text(segment)) or '（空行）'
            row_class = "row folded-row" if segment["kind"] == "folded" else "row"
            if segment.get("human_correction"):
                row_class += " has-human"
            parts += [f'<div class="{row_class}"><div class="{e(segment["kind"])}"><small>{e(label)}</small>',
                      f'<pre class="bodytext">{text}</pre>' + _human_html(segment) + '</div><details><summary>查看原文与规则</summary>',
                      f'<p class="meta">{e(segment["rule"])} · 字节 '
                      f'[{segment["byte_start"]}, {segment["byte_end"]})</p>',
                      f'<pre>{e(segment["raw_text"])}</pre></details></div>']
        parts.append('</section>')
    for offset, field in enumerate(report["fields"], len(report["stories"])):
        parts += [f'<section id="sample-{offset}"><h2>{e(field["label"])}</h2>',
                  f'<p class="meta">{e(field["source"]["path"])}<br>{e(field["source"]["pointer"])}</p>']
        for block in field["text_blocks"]:
            parts += [f'<p class="meta">{e(block["source"]["pointer"])} · 原始 '
                      f'L{block["source"]["line_start"]}–{block["source"]["line_end"]}</p>',
                      f'<pre class="bodytext">{e(block.get("display_override", block["value"]))}</pre>' + _human_html(block)]
        parts += ['<h3>原始条件与标识</h3><p>值保持原样；不推断人物身份、实际解锁或剧情发生时间。</p>']
        for condition in field["conditions"]:
            parts += [f'<p><code>{e(condition["key"])}</code> = '
                      f'<code>{e(json.dumps(condition["value"], ensure_ascii=False))}</code><br>'
                       f'<small>{e(condition["source"]["pointer"])}</small></p>' + _human_html(condition)]
        parts.append('<h3>原始标题及其他元数据</h3><p>保留源字段名；播放位置、形式等不作为剧情条件。</p>')
        for item in field["metadata"]:
            parts.append(f'<p><code>{e(item["key"])}</code> = '
                         f'<code>{e(json.dumps(item["value"], ensure_ascii=False))}</code><br>'
                         f'<small>{e(item["source"]["pointer"])}</small></p>' + _human_html(item))
        parts += ['<details><summary>查看完整父容器、原始字面值与来源</summary>',
                  f'<pre>{e(_json(field["source"]))}</pre><pre>{e(field["raw_text"])}</pre></details></section>']
    parts.append('</div></main></html>\n')
    return '\n'.join(parts)


def export(report: dict, output: str | Path) -> None:
    """Create a fresh directory; never overwrite a previous report."""
    files = (("samples.json", _json(report)), ("reading.md", render_markdown(report)),
             ("comparison.html", render_html(report)))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    for name, content in files:
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="固定小样本阅读稿；原文库只读，输出目录须不存在")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = build(args.db)
        export(report, args.output)
        print(_json({"output": str(args.output), "stories": len(report["stories"]),
                     "structured_samples": len(report["fields"]), "version": VERSION}))
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
