"""Strict JSON value locations in unchanged UTF-8 source bytes.

Spans exclude surrounding whitespace and the optional initial UTF-8 BOM.
Nodes are returned in source preorder, including the root and empty containers.
Object keys form pointer tokens; they are not separate value nodes. Scanning is
linear in source size plus emitted pointers, without decoding container subtrees
or allocating a character-to-byte offset table. Only scalar tokens are decoded.

Numeric support follows Python's JSON decoder and integer conversion limits;
otherwise valid numeric literals that overflow to a non-finite float (for
example, 1e999) are rejected as a supported-value boundary, not a grammar error.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any


_SPACE = re.compile(rb"[ \t\r\n]*")
_STRING_SPECIAL = re.compile(rb'["\\]')
_NUMBER = re.compile(rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_INDEX = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_BAD_ESCAPE = re.compile(r"~(?:[^01]|$)")


class JsonFieldError(ValueError):
    """Invalid JSON source, unsupported nesting, or unresolved JSON Pointer."""


@dataclass(frozen=True, slots=True)
class FieldSpan:
    pointer: str
    json_type: str
    byte_start: int
    byte_end: int


class _Parser:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.position = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
        self.fields: list[FieldSpan] = []

    def _fail(self, message: str) -> None:
        raise JsonFieldError(f"{message} at byte {self.position}")

    def _space(self) -> None:
        self.position = _SPACE.match(self.raw, self.position).end()

    def _take(self, byte: int) -> bool:
        if self.position < len(self.raw) and self.raw[self.position] == byte:
            self.position += 1
            return True
        return False

    def _expect(self, byte: int) -> None:
        if not self._take(byte):
            self._fail(f"Expected {chr(byte)!r}")

    def _string(self) -> str:
        start = self.position
        cursor = start + 1
        while match := _STRING_SPECIAL.search(self.raw, cursor):
            cursor = match.end()
            if match[0] == b'"':
                self.position = cursor
                value = json.loads(self.raw[start:cursor])
                # json.loads accepts isolated UTF-16 surrogates in escapes.
                value.encode("utf-8", errors="strict")
                return value
            cursor += 1  # Skip the byte escaped by this backslash.
        self._fail("Unterminated string")

    def _object(self, pointer: str) -> None:
        self.position += 1
        self._space()
        if self._take(ord("}")):
            return
        keys: set[str] = set()
        while True:
            if self.position >= len(self.raw) or self.raw[self.position] != ord('"'):
                self._fail("Expected object key")
            key = self._string()
            if key in keys:
                self._fail(f"Duplicate object key {key!r}")
            keys.add(key)
            self._space()
            self._expect(ord(":"))
            self._space()
            self._value(pointer + "/" + key.replace("~", "~0").replace("/", "~1"))
            self._space()
            if self._take(ord("}")):
                return
            self._expect(ord(","))
            self._space()

    def _array(self, pointer: str) -> None:
        self.position += 1
        self._space()
        if self._take(ord("]")):
            return
        index = 0
        while True:
            self._value(pointer + "/" + str(index))
            index += 1
            self._space()
            if self._take(ord("]")):
                return
            self._expect(ord(","))
            self._space()

    def _value(self, pointer: str) -> None:
        start = self.position
        if start >= len(self.raw):
            self._fail("Expected JSON value")
        first = self.raw[start]
        if first in (ord("{"), ord("[")):
            kind = "object" if first == ord("{") else "array"
            slot = len(self.fields)
            self.fields.append(FieldSpan(pointer, kind, start, start))
            if kind == "object":
                self._object(pointer)
            else:
                self._array(pointer)
            self.fields[slot] = FieldSpan(pointer, kind, start, self.position)
            return
        if first == ord('"'):
            kind = "string"
            self._string()
        elif first in b"-0123456789":
            kind = "number"
            match = _NUMBER.match(self.raw, start)
            if match is None:
                self._fail("Invalid number")
            self.position = match.end()
            value = json.loads(match[0])
            if isinstance(value, float) and not math.isfinite(value):
                self._fail("Non-finite number")
        else:
            for literal, kind in ((b"true", "boolean"), (b"false", "boolean"),
                                  (b"null", "null")):
                if self.raw.startswith(literal, start):
                    self.position += len(literal)
                    break
            else:
                self._fail("Expected JSON value")
        self.fields.append(FieldSpan(pointer, kind, start, self.position))


def parse_fields(raw: bytes) -> list[FieldSpan]:
    """Validate UTF-8 JSON and locate every value in its original byte stream.

    Reject duplicate decoded keys, invalid Unicode strings, non-finite numbers
    (including float overflow), and excessive depth or integer conversion limits
    imposed by Python. All validation failures raise :class:`JsonFieldError`.
    """
    if not isinstance(raw, bytes):
        raise JsonFieldError("JSON source must be bytes")
    try:
        raw.decode("utf-8", errors="strict")
        parser = _Parser(raw)
        parser._space()
        parser._value("")
        parser._space()
        if parser.position != len(raw):
            parser._fail("Unexpected trailing content")
        return parser.fields
    except JsonFieldError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise JsonFieldError(f"Invalid JSON: {exc}") from exc


def resolve_pointer(document: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 string pointer; URI fragments are not accepted.

    Array tokens use canonical nonnegative ASCII indices. Object tokens always
    remain strings, including empty keys, numeric keys and the literal ``-``.
    """
    if not isinstance(pointer, str):
        raise JsonFieldError("JSON Pointer must be a string")
    try:
        pointer.encode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise JsonFieldError("JSON Pointer must be valid Unicode") from exc
    if pointer == "":
        return document
    if not pointer.startswith("/") or _BAD_ESCAPE.search(pointer):
        raise JsonFieldError(f"Invalid JSON Pointer: {pointer!r}")
    current = document
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if token not in current:
                raise JsonFieldError(f"Missing object key {token!r} in {pointer!r}")
            current = current[token]
        elif isinstance(current, list):
            if not _INDEX.fullmatch(token):
                raise JsonFieldError(f"Invalid array index {token!r} in {pointer!r}")
            # Check length before conversion, including Python's digit limit.
            if len(token) > len(str(len(current))) or int(token) >= len(current):
                raise JsonFieldError(f"Array index out of range in {pointer!r}")
            current = current[int(token)]
        else:
            raise JsonFieldError(f"Cannot descend into a scalar in {pointer!r}")
    return current
