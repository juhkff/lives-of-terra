"""Conservative, deterministic reading segments with complete UTF-8 provenance.

This sample rule set is not a story engine: resource IDs stay literal, names do
not resolve identities, and Predicate references do not establish branch scope.
Each physical line is a segment, including folded playback commands. Dialogue
bodies and supported quoted subtitle text are never parsed or reformatted.
Unknown tags, malformed syntax and unsupported tag escapes remain visible.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .raw import _line_spans


# Keep the development contract stable; code SHA256 identifies rule revisions.
VERSION = "compact-sample-v1"

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BARE_VALUE = re.compile(r"[A-Za-z0-9_.$#:+/\-]+")
_NONNEGATIVE_NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")

# Labels describe the playback operation, never the meaning of a resource ID.
# Only selected literal attributes are included in the short cue. All attributes
# remain in the segment and the full source remains in raw_text.
_CUES = {
    "background": ("背景资源", ("image",)),
    "character": ("立绘资源", ("name", "name2", "focus")),
    "charslot": ("立绘槽位资源", ("slot", "name", "focus", "duration")),
    "image": ("图像资源", ("image",)),
    "playmusic": ("音乐资源", ("intro", "key")),
    "stopmusic": ("停止音乐", ()),
    "playsound": ("音效资源", ("key",)),
    "stopsound": ("停止音效", ("key",)),
    "camerashake": ("镜头震动", ()),
    "imagetween": ("图像变换", ()),
    "showitem": ("道具图像资源", ("image",)),
    "hideitem": ("隐藏道具图像", ()),
}
_CUE_ATTRIBUTES = {
    "background": {"image", "x", "y", "xscale", "yscale", "fadetime", "screenadapt", "block"},
    "character": {"name", "name2", "focus", "fadetime", "block"},
    "charslot": {"slot", "name", "focus", "duration"},
    "image": {"image", "x", "y", "xscale", "yscale", "fadetime", "screenadapt", "block"},
    "playmusic": {"intro", "key", "volume", "crossfade", "delay"},
    "stopmusic": {"fadetime"},
    "playsound": {"key", "volume", "delay"},
    "stopsound": {"key", "fadetime"},
    "camerashake": {"duration", "xstrength", "ystrength", "vibrato", "randomness", "fadeout", "block"},
    "imagetween": {"xfrom", "yfrom", "xto", "yto", "xscalefrom", "yscalefrom", "xscaleto",
                   "yscaleto", "duration", "block"},
    "showitem": {"image"},
    "hideitem": set(),
}
_FOLD_LABELS = {
    "delay": "等待", "dialog": "对话界面", "header": "播放标题设置",
    "blocker": "遮罩设置",
}
_SUBTITLE_ATTRIBUTES = {
    "text", "x", "y", "alignment", "size", "delay", "width", "multi",
    "duration", "hidelog", "block", "fadetime", "afrom", "ato",
}


class _TagError(ValueError):
    """A line beginning with a bracket cannot be converted safely."""


@dataclass
class _Tag:
    command: str
    attributes: dict[str, str]
    quoted: set[str]
    end: int

    def values(self) -> dict[str, str]:
        return {key.lower(): value for key, value in self.attributes.items()}


class _TagParser:
    """Small cursor parser; commas and closing brackets inside quotes are data."""

    def __init__(self, text: str):
        self.text = text
        self.cursor = 0
        self.attributes: dict[str, str] = {}
        self.keys: set[str] = set()
        self.quoted: set[str] = set()

    def whitespace(self) -> None:
        while self.cursor < len(self.text) and self.text[self.cursor] in " \t":
            self.cursor += 1

    def expect(self, token: str) -> None:
        self.whitespace()
        if not self.text.startswith(token, self.cursor):
            raise _TagError(f"指令语法不完整，预期 {token!r}")
        self.cursor += len(token)

    def identifier(self) -> str:
        self.whitespace()
        match = _IDENTIFIER.match(self.text, self.cursor)
        if match is None:
            raise _TagError("指令名或属性名无效")
        self.cursor = match.end()
        return match.group()

    def attribute(self, key: str) -> None:
        normalized = key.lower()
        if normalized in self.keys:
            raise _TagError(f"重复属性 {key!r}（忽略大小写）")
        self.expect("=")
        self.whitespace()
        if self.cursor == len(self.text):
            raise _TagError("属性缺少值")
        if self.text[self.cursor] in "\"'":
            quote = self.text[self.cursor]
            start = self.cursor = self.cursor + 1
            while self.cursor < len(self.text) and self.text[self.cursor] != quote:
                if self.text[self.cursor] == "\\":
                    raise _TagError("不支持属性中的转义")
                self.cursor += 1
            if self.cursor == len(self.text):
                raise _TagError("属性引号未闭合")
            value = self.text[start:self.cursor]
            self.cursor += 1
            self.quoted.add(normalized)
        else:
            match = _BARE_VALUE.match(self.text, self.cursor)
            if match is None:
                raise _TagError("属性值格式不支持")
            value = match.group()
            self.cursor = match.end()
        self.attributes[key] = value
        self.keys.add(normalized)

    def attribute_list(self, closing: str) -> None:
        self.whitespace()
        if self.text.startswith(closing, self.cursor):
            self.cursor += len(closing)
            return
        self.attribute(self.identifier())
        self.attribute_tail(closing)

    def attribute_tail(self, closing: str) -> None:
        while True:
            self.whitespace()
            if self.text.startswith(closing, self.cursor):
                self.cursor += len(closing)
                return
            self.expect(",")
            self.attribute(self.identifier())

    def parse(self) -> _Tag:
        self.expect("[")
        command = self.identifier()
        self.whitespace()
        if command.lower() == "name":
            self.attribute(command)
            if "name" not in self.quoted:
                raise _TagError("显示名必须使用引号")
            self.attribute_tail("]")
        elif self.text.startswith("(", self.cursor):
            self.cursor += 1
            self.attribute_list(")")
            self.expect("]")
        else:
            self.expect("]")
        return _Tag(command.lower(), self.attributes, self.quoted, self.cursor)


def _foldable(tag: _Tag) -> bool:
    """Whitelist playback-only forms; unfamiliar attributes are never folded."""
    values = tag.values()
    keys = set(values)
    if tag.command == "delay":
        return keys == {"time"} and bool(_NONNEGATIVE_NUMBER.fullmatch(values["time"]))
    if tag.command == "dialog":
        return keys <= {"fadetime", "block"} and all(
            value.lower() in {"true", "false"} if key == "block"
            else bool(_NONNEGATIVE_NUMBER.fullmatch(value))
            for key, value in values.items()
        )
    if tag.command == "header":
        return (
            keys == {"key", "is_skippable", "fit_mode"}
            and {"key", "fit_mode"} <= tag.quoted
            and values["is_skippable"].lower() in {"true", "false"}
            and values["fit_mode"] == "BLACK_MASK"
        )
    if tag.command == "blocker":
        numeric = {"a", "r", "g", "b", "afrom", "rfrom", "gfrom", "bfrom", "initr"}
        return bool(keys) and keys <= numeric | {"fadetime", "block"} and all(
            value.lower() in {"true", "false"} if key == "block"
            else bool((_NONNEGATIVE_NUMBER if key == "fadetime" else _NUMBER).fullmatch(value))
            for key, value in values.items()
        )
    return False


def _convert_line(content: str) -> tuple[str, str, str, dict[str, str], str | None]:
    """Return kind, reading text, rule, attributes and optional raw speaker."""
    if not content.strip(" \t"):
        return "blank", "", "blank.physical-line", {}, None
    if not content.lstrip(" \t").startswith("["):
        return "text", content, "text.literal", {}, None
    tag = _TagParser(content).parse()
    values = tag.values()
    if tag.command == "name":
        return "dialogue", content[tag.end:], "dialogue.name-prefix", tag.attributes, values["name"]
    if content[tag.end:].strip(" \t"):
        raise _TagError("指令后有正文或其他指令，整行保留")
    if tag.command in _FOLD_LABELS:
        if not _foldable(tag):
            raise _TagError(f"{tag.command} 不符合可折叠的已知播放语法")
        return (
            "folded", f"〔折叠：{_FOLD_LABELS[tag.command]}〕",
            f"fold.{tag.command}", tag.attributes, None,
        )
    if tag.command == "decision":
        if values.keys() != {"options", "values"}:
            raise _TagError("Decision 必须且仅含 options 和 values，附加参数语义未解释")
        text = f"〔选项：{values['options']}；原始值：{values['values']}；作用域未解释〕"
        return "choice", text, "choice.raw-options-values", tag.attributes, None
    if tag.command == "predicate":
        if values.keys() != {"references"}:
            raise _TagError("Predicate 必须且仅含 references，附加参数语义未解释")
        text = f"〔条件原始引用：{values['references']}；作用域未解释〕"
        return "condition", text, "condition.raw-references", tag.attributes, None
    if tag.command == "subtitle":
        extra = values.keys() - _SUBTITLE_ATTRIBUTES
        if extra:
            raise _TagError(f"subtitle 存在未解释参数：{', '.join(sorted(extra))}")
        if "text" in values:
            if "text" not in tag.quoted:
                raise _TagError("Subtitle 的 text 必须使用引号")
            if values["text"]:
                return "text", values["text"], "text.subtitle-literal", tag.attributes, None
            return "cue", "〔字幕指令：空文本〕", "cue.subtitle-empty-text", tag.attributes, None
        return "cue", "〔字幕指令：无正文〕", "cue.subtitle-no-text", tag.attributes, None
    if tag.command in _CUES:
        extra = values.keys() - _CUE_ATTRIBUTES[tag.command]
        if extra:
            raise _TagError(f"{tag.command} 存在未解释参数：{', '.join(sorted(extra))}")
        label, visible = _CUES[tag.command]
        details = "，".join(f"{key}={values[key]}" for key in visible if key in values)
        text = f"〔{label}{'：' + details if details else ''}〕"
        return "cue", text, f"cue.{tag.command}", tag.attributes, None
    raise _TagError(f"未知指令 {tag.command!r}")


def convert_story(raw: bytes) -> dict:
    """Convert valid UTF-8 bytes, retaining every byte exactly once in raw_text.

    Byte ranges are half-open; line ranges are inclusive and 1-based, sharing
    ``lot.raw`` physical LF/CRLF/CR conventions. A terminal newline adds no line.
    Source characters include BOM and line endings. Reading characters count
    every segment's text (including cue and fold labels), excluding speaker
    labels and presentation separators. Invalid UTF-8 raises UnicodeDecodeError
    as in the raw importer; no lossy decoding or normalization is performed.
    """
    source = raw.decode("utf-8", errors="strict")
    spans = _line_spans(raw)
    segments = []
    warnings = []
    for number, start, end in spans:
        raw_text = raw[start:end].decode("utf-8", errors="strict")
        original_content = raw_text.removesuffix("\n").removesuffix("\r")
        content = original_content
        if number == 1:
            content = content.removeprefix("\ufeff")
        try:
            kind, text, rule, attributes, speaker = _convert_line(content)
        except _TagError as exc:
            kind, text, rule, attributes, speaker = (
                "unknown", original_content, "unknown.preserve-line", {}, None,
            )
            warnings.append(f"第 {number} 行：{exc}")
        segment = {
            "kind": kind, "text": text, "raw_text": raw_text,
            "line_start": number, "line_end": number,
            "byte_start": start, "byte_end": end,
            "rule": rule, "attributes": attributes,
        }
        if kind == "dialogue":
            segment["speaker"] = speaker
        segments.append(segment)
    stats = {
        "source_lines": len(spans),
        "source_chars": len(source),
        "reading_chars": sum(len(segment["text"]) for segment in segments),
        "folded_lines": sum(segment["kind"] == "folded" for segment in segments),
        "unknown_lines": sum(segment["kind"] == "unknown" for segment in segments),
    }
    return {"version": VERSION, "segments": segments, "stats": stats, "warnings": warnings}
