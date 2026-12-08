"""Conservative, deterministic reading segments with complete UTF-8 provenance.

This sample rule set is not a story engine: resource IDs stay literal, names do
not resolve identities, and Predicate references do not establish branch scope.
Each physical line is a segment, including folded playback commands. Supported
body text is copied literally. Unknown tags, malformed syntax and unsupported
tag escapes remain visible.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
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
_POPUP_ATTRIBUTES = {
    "dialoghead", "dialogx", "dialogy", "protecttime", "animstyle", "black", "focusstyle",
    "tilex", "tiley", "searchbtninchildren", "target", "anchor", "focusheight", "focuswidth",
    "focusx", "focusy",
}
_STICKER_ATTRIBUTES = {
    "id", "text", "x", "y", "alignment", "size", "delay", "width", "multi", "duration",
    "hidelog", "block", "afrom", "ato",
}
_TUTORIAL_ATTRIBUTES = _POPUP_ATTRIBUTES | set(
    "waitforsignal endx endy startx starty startanchor endtilex endtiley charid "
    "startcardindex posx posy endanchor cardindex startrightstart rightstart starttilex starttiley "
    "abortforsignal battletarget endbattletarget importantclick startbattletarget".split()
)
_CONTINUED_OPEN = re.compile(r"^[ \t]*\[[ \t]*(tutorial|popupdialog)[ \t]*\(", re.I | re.ASCII)
_MORE_FIELDS = re.compile(r",[ \t]*\\[ \t]*$")
_MAX_FIELD_LINES = 4
_RESOURCE = re.compile(r"[A-Za-z0-9_]+")
_POSITION = re.compile(r"[+-]?[0-9]+,[+-]?[0-9]+")
_SLOT_POSITION = re.compile(rf"[ \t]*{_NUMBER.pattern}[ \t]*,[ \t]*{_NUMBER.pattern}[ \t]*")
_PLAYBACK_NUMBER = re.compile(rf"-?{_NONNEGATIVE_NUMBER.pattern}")
_BOOL = {"true", "false"}
_SLOT_PAIRS = ({"posfrom", "posto"}, {"afrom", "ato"}, {"bstart", "bend"})
_SLOT_SWITCHES = {"block", "isblock"}
_SLOT_EXTENDED = _SLOT_SWITCHES.union(*_SLOT_PAIRS)
_PLAY_SOUND_EXTENDED = {"channel", "loop", "block", "fadetime"}
_ACTION_FIELDS = {
    "move": {"xpos", "ypos", "power", "times"},
    "jump": {"xpos", "ypos", "power", "times"},
    "shake": {"power", "times"},
    "exit": {"direction"},
    "zoom": {"scale", "xpos", "ypos"},
}
_ACTION_COMMON = {"name", "type", "block", "isblock", "fadetime", "duration", "delay"}
_EXTENDED_LABELS = {
    "charslot": "立绘槽位设置", "playsound": "音效设置",
    "stopsound": "停止音效", "characteraction": "角色动作设置",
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
        self.command = ""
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
                    escaped = self.text[self.cursor + 1:self.cursor + 2]
                    if self.command != "sticker" or normalized != "text" or escaped not in {"n", "t"}:
                        raise _TagError("不支持属性中的转义")
                    # Advance past the pair without decoding it in the slice below.
                    self.cursor += 1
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
        self.command = command.lower()
        self.whitespace()
        if self.command == "name":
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
        return _Tag(self.command, self.attributes, self.quoted, self.cursor)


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


_Reading = tuple[str, str, str, dict[str, str], str | None]


def _slot_settings(tag: _Tag, values: dict[str, str]) -> bool:
    extra = values.keys() - _CUE_ATTRIBUTES["charslot"]
    if not extra or extra - _SLOT_EXTENDED:
        return False
    switches = extra & _SLOT_SWITCHES
    if len(switches) > 1 or any(key in tag.quoted or values[key] not in _BOOL for key in switches):
        return False
    if any(len(extra & pair) == 1 for pair in _SLOT_PAIRS):
        return False
    for key in extra - switches:
        value = values[key]
        if key in _SLOT_PAIRS[0]:
            if key not in tag.quoted or not _SLOT_POSITION.fullmatch(value):
                return False
        elif not _NUMBER.fullmatch(value) or not 0 <= Decimal(value) <= 1:
            return False
    return True


def _quoted_token(tag: _Tag, values: dict[str, str], key: str) -> bool:
    return key in tag.quoted and _BARE_VALUE.fullmatch(values[key]) is not None


def _bare_numbers(tag: _Tag, values: dict[str, str], keys: set[str]) -> bool:
    return all(key not in tag.quoted and _PLAYBACK_NUMBER.fullmatch(values[key]) for key in keys)


def _sound_settings(tag: _Tag, values: dict[str, str]) -> bool:
    keys = values.keys()
    if tag.command == "stopsound":
        return (keys <= {"channel", "key", "fadetime"} and _quoted_token(tag, values, "channel")
                and ("key" not in keys or _quoted_token(tag, values, "key"))
                and _bare_numbers(tag, values, keys & {"fadetime"}))
    return (bool(keys & _PLAY_SOUND_EXTENDED) and keys <= _CUE_ATTRIBUTES["playsound"] | _PLAY_SOUND_EXTENDED
            and _quoted_token(tag, values, "key")
            and ("channel" not in keys or _quoted_token(tag, values, "channel"))
            and ("loop" not in keys or values["loop"] in _BOOL)
            and ("block" not in keys or ("block" not in tag.quoted and values["block"] in _BOOL))
            and _bare_numbers(tag, values, keys & {"volume", "delay", "fadetime"}))


def _action_settings(tag: _Tag, values: dict[str, str]) -> bool:
    name, action = values.get("name"), values.get("type")
    if not {"name", "type"} <= tag.quoted or name not in {"left", "middle", "right"} or action not in _ACTION_FIELDS:
        return False
    keys = values.keys()
    if keys - (_ACTION_COMMON | _ACTION_FIELDS[action]):
        return False
    switches = keys & _SLOT_SWITCHES
    if len(switches) > 1 or any(key in tag.quoted or values[key] not in _BOOL for key in switches):
        return False
    if action == "move" and not keys & {"xpos", "ypos"}:
        return False
    if action == "exit" and ("direction" not in tag.quoted or values["direction"] not in {"left", "right"}):
        return False
    if action == "zoom" and "scale" not in keys:
        return False
    return _bare_numbers(tag, values, keys - {"name", "type", "direction"} - switches)


_EXTENDED_PLAYBACK = {
    "charslot": _slot_settings, "playsound": _sound_settings,
    "stopsound": _sound_settings, "characteraction": _action_settings,
}


def _is_body(tail: str) -> bool:
    candidate = tail.strip(" \t")
    return bool(candidate and not candidate.startswith("[") and not candidate.endswith("\\"))


def _text_tail(tag: _Tag, values: dict[str, str]) -> bool:
    """Match the observed task/guide tails and keep their metadata literal."""
    keys = values.keys()
    if tag.command == "dialog" and keys in ({"head", "delay"}, {"style", "delay"}, {"head", "style", "delay"}):
        if "delay" in tag.quoted or not _NONNEGATIVE_NUMBER.fullmatch(values["delay"]):
            return False
        if "head" in values and ("head" not in tag.quoted or not _RESOURCE.fullmatch(values["head"])):
            return False
        styles = {"self", "other"} if "head" in values else {"ask", "answer"}
        return "style" not in values or ("style" in tag.quoted and values["style"] in styles)
    if tag.command == "dialog":
        return not keys
    if tag.command == "narration":
        if keys == {"delay"}:
            return "delay" not in tag.quoted and bool(_NONNEGATIVE_NUMBER.fullmatch(values["delay"]))
        if keys == {"style"}:
            return "style" in tag.quoted and values["style"] in {"next", "submit", "finish"}
        return not keys
    if tag.command == "animtext" and keys == {"id", "name", "style", "pos", "block"}:
        return (tag.quoted == {"id", "name", "style", "pos"} and values["block"] == "false"
                and all(_RESOURCE.fullmatch(values[key]) for key in ("id", "name"))
                and bool(_POSITION.fullmatch(values["pos"]))
                and values["style"] in {"avg_both", "avg_only_medium", "avg_only_heavy"})
    return False


def _continued_group(lines: list[str], start: int, opener: re.Match[str]) -> list[_Reading]:
    """Recognize bounded whole commands, keeping each metadata field on its own line."""
    command = opener[1].lower()
    allowed = _TUTORIAL_ATTRIBUTES if command == "tutorial" else _POPUP_ATTRIBUTES
    groups: list[tuple[dict[str, str], str]] = []
    seen: set[str] = set()
    has_portrait = False
    prefix = f"[{command}("
    for index in range(start, min(start + _MAX_FIELD_LINES, len(lines))):
        part = lines[index][opener.end():] if index == start else lines[index]
        # Parse the real closing bracket first. A comma + continuation marker
        # can otherwise terminate a complete list fragment on this line.
        continuation = None
        try:
            tag = _TagParser(prefix + part).parse()
        except _TagError:
            continuation = _MORE_FIELDS.search(part)
            if continuation is None:
                return []
            try:
                tag = _TagParser(prefix + part[:continuation.start()] + ")]").parse()
            except _TagError:
                return []
        values = tag.values()
        if not values or values.keys() & seen or values.keys() - allowed:
            return []
        has_portrait |= "dialoghead" in tag.quoted and bool(values["dialoghead"])
        seen.update(values)
        groups.append((tag.attributes, ""))
        if continuation is not None:
            continue

        if (index == start or command == "popupdialog") and not has_portrait:
            return []
        tail = part[tag.end - len(prefix):]
        if tail.strip(" \t") == "\\":
            if index + 1 == len(lines) or not _is_body(lines[index + 1]):
                return []
        elif _is_body(tail) and has_portrait:
            groups[-1] = (tag.attributes, tail)
        elif tail.strip(" \t"):
            return []
        return [("text", body, f"text.{command}-tail", attrs, None) if body else
                ("cue", "〔教程设置〕" if command == "tutorial" else "〔弹窗设置〕",
                 f"cue.{command}-continued", attrs, None) for attrs, body in groups]
    return []


def _continued_readings(contents: list[str]) -> dict[int, _Reading]:
    readings = {}
    for index, line in enumerate(contents):
        if index in readings or not line.rstrip(" \t").endswith("\\"):
            continue
        opener = _CONTINUED_OPEN.match(line)
        if opener is not None:
            readings.update((index + offset, value)
                            for offset, value in enumerate(_continued_group(contents, index, opener)))
    return readings


def _convert_line(content: str, *, expand_body_commands: bool = True) -> _Reading:
    """Return kind, reading text, rule, attributes and optional raw speaker."""
    if not content.strip(" \t"):
        return "blank", "", "blank.physical-line", {}, None
    if not content.lstrip(" \t").startswith("["):
        return "text", content, "text.literal", {}, None
    tag = _TagParser(content).parse()
    values = tag.values()
    tail = content[tag.end:]
    if tag.command == "name":
        return "dialogue", tail, "dialogue.name-prefix", tag.attributes, values["name"]
    if tail.strip(" \t"):
        # A continuation marker or another apparent instruction is not literal prose.
        if expand_body_commands and tail.strip(" \t") != "\\" and not tail.lstrip(" \t").startswith("["):
            if tag.command == "multiline" and values.keys() <= {"name", "end", "delay"}:
                if "end" in values and ("end" in tag.quoted or values["end"].lower() != "true"):
                    raise _TagError("multiline 的 end 不符合已见格式")
                if "delay" in values:
                    delay = values["delay"]
                    if "delay" in tag.quoted or not _NONNEGATIVE_NUMBER.fullmatch(delay) or not delay.strip("0."):
                        raise _TagError("multiline 的 delay 不符合已见格式")
                if "name" in values:
                    if "name" not in tag.quoted or not values["name"].strip(" \t"):
                        raise _TagError("multiline 的 name 必须是非空引号值")
                    return "dialogue", tail, "dialogue.multiline-name", tag.attributes, values["name"]
                return "text", tail, "text.multiline-tail", tag.attributes, None
            if (tag.command == "popupdialog" and values.keys() <= _POPUP_ATTRIBUTES
                    and "dialoghead" in tag.quoted and values["dialoghead"]):
                return "text", tail, "text.popupdialog-tail", tag.attributes, None
            if (_is_body(tail) and tag.command == "tutorial" and values.keys() <= _TUTORIAL_ATTRIBUTES
                    and "dialoghead" in tag.quoted and values["dialoghead"]):
                return "text", tail, "text.tutorial-tail", tag.attributes, None
            if _is_body(tail) and _text_tail(tag, values):
                return "text", tail, f"text.{tag.command}-tail", tag.attributes, None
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
    if (expand_body_commands and tag.command == "sticker" and values.keys() <= _STICKER_ATTRIBUTES
            and "text" in tag.quoted and values["text"].strip(" \t")):
        return "text", values["text"], "text.sticker-literal", tag.attributes, None
    if expand_body_commands and tag.command in _EXTENDED_PLAYBACK and _EXTENDED_PLAYBACK[tag.command](tag, values):
        label = _EXTENDED_LABELS[tag.command]
        details = "，".join(f"{key}={value}" for key, value in tag.attributes.items())
        return "cue", f"〔{label}：{details}〕", f"cue.{tag.command}-extended", tag.attributes, None
    if tag.command in _CUES:
        extra = values.keys() - _CUE_ATTRIBUTES[tag.command]
        if extra:
            raise _TagError(f"{tag.command} 存在未解释参数：{', '.join(sorted(extra))}")
        label, visible = _CUES[tag.command]
        details = "，".join(f"{key}={values[key]}" for key in visible if key in values)
        text = f"〔{label}{'：' + details if details else ''}〕"
        return "cue", text, f"cue.{tag.command}", tag.attributes, None
    raise _TagError(f"未知指令 {tag.command!r}")


def convert_story(raw: bytes, *, expand_body_commands: bool = True) -> dict:
    """Convert valid UTF-8 bytes, retaining every byte exactly once in raw_text.

    Byte ranges are half-open; line ranges are inclusive and 1-based, sharing
    ``lot.raw`` physical LF/CRLF/CR conventions. A terminal newline adds no line.
    Source characters include BOM and line endings. Reading characters count
    every segment's text (including cue and fold labels), excluding speaker
    labels and presentation separators. Invalid UTF-8 raises UnicodeDecodeError
    as in the raw importer; no lossy decoding or normalization is performed.
    Corpus callers disable expanded command rules for known auxiliary reports.
    """
    source = raw.decode("utf-8", errors="strict")
    spans = _line_spans(raw)
    segments = []
    warnings = []
    raw_lines = [raw[start:end].decode("utf-8", errors="strict") for _, start, end in spans]
    originals = [line.removesuffix("\n").removesuffix("\r") for line in raw_lines]
    contents = [originals[0].removeprefix("\ufeff"), *originals[1:]] if originals else []
    continued = _continued_readings(contents) if expand_body_commands else {}
    for (number, start, end), raw_text, original_content, content in zip(spans, raw_lines, originals, contents):
        try:
            reading = continued.get(number - 1)
            kind, text, rule, attributes, speaker = reading if reading is not None else _convert_line(
                content, expand_body_commands=expand_body_commands)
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
