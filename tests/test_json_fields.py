"""JSON locations and pointers: synthetic fixtures, no corpus or database writes."""

from dataclasses import FrozenInstanceError
import json
import sys
import unittest

from lot.json_fields import FieldSpan, JsonFieldError, parse_fields, resolve_pointer


class JsonFieldsTests(unittest.TestCase):
    def assert_nodes(self, raw, expected):
        fields = parse_fields(raw)
        document = json.loads(raw)
        self.assertEqual(len(fields), len(expected))
        self.assertEqual([field.pointer for field in fields], list(expected))
        self.assertEqual(len({field.pointer for field in fields}), len(fields))
        for field in fields:
            with self.subTest(pointer=field.pointer):
                kind, value, literal = expected[field.pointer]
                self.assertEqual(field.json_type, kind)
                self.assertGreaterEqual(field.byte_start, 0)
                self.assertGreater(field.byte_end, field.byte_start)
                self.assertLessEqual(field.byte_end, len(raw))
                fragment = raw[field.byte_start:field.byte_end]
                self.assertEqual(fragment, literal)
                self.assertEqual(json.loads(fragment), value)
                self.assertEqual(resolve_pointer(document, field.pointer), value)
        return fields

    def test_byte_spans_preserve_bom_crlf_chinese_escapes_and_whitespace(self):
        body = (
            '{\r\n  "中文/~": {"": ["阿米娅\\n\\u4e2d\\ud83d\\ude00", '
            '{}, [], null, true, false, -0, 1.250e+02]},\r\n'
            '  "~1": "\\\"\\\\\\/\\b\\f\\r\\t", "0": "零", "空": ""\r\n}'
        ).encode("utf-8")
        raw = b"\xef\xbb\xbf \t\r\n" + body + b"\r\n "
        document = json.loads(raw)
        nested = body[body.index(b'{""'):body.index(b']},') + 2]
        array = nested[5:-1]
        expected = {
            "": ("object", document, body),
            "/中文~1~0": ("object", document["中文/~"], nested),
            "/中文~1~0/": ("array", document["中文/~"][""], array),
            "/中文~1~0//0": ("string", "阿米娅\n中😀", '"阿米娅\\n\\u4e2d\\ud83d\\ude00"'.encode()),
            "/中文~1~0//1": ("object", {}, b"{}"),
            "/中文~1~0//2": ("array", [], b"[]"),
            "/中文~1~0//3": ("null", None, b"null"),
            "/中文~1~0//4": ("boolean", True, b"true"),
            "/中文~1~0//5": ("boolean", False, b"false"),
            "/中文~1~0//6": ("number", 0, b"-0"),
            "/中文~1~0//7": ("number", 125.0, b"1.250e+02"),
            "/~01": ("string", '"\\/\b\f\r\t', b'"\\\"\\\\\\/\\b\\f\\r\\t"'),
            "/0": ("string", "零", '"零"'.encode()),
            "/空": ("string", "", b'""'),
        }
        fields = self.assert_nodes(raw, expected)
        self.assertEqual(fields[0].byte_start, 7)
        self.assertEqual(fields[0].byte_end, len(raw) - 3)

    def test_all_root_types_and_empty_nested_containers(self):
        roots = [(b"{}", "object", {}), (b"[]", "array", []),
                 (b'""', "string", ""), (b"0", "number", 0),
                 (b"-2.5E-2", "number", -0.025), (b"true", "boolean", True),
                 (b"false", "boolean", False), (b"null", "null", None)]
        for literal, kind, value in roots:
            with self.subTest(literal=literal):
                self.assert_nodes(b" \r\n" + literal + b"\t", {"": (kind, value, literal)})
        self.assert_nodes(b'[{"":[]},[{}]]', {
            "": ("array", [{"": []}, [{}]], b'[{"":[]},[{}]]'),
            "/0": ("object", {"": []}, b'{"":[]}'),
            "/0/": ("array", [], b"[]"),
            "/1": ("array", [{}], b"[{}]"),
            "/1/0": ("object", {}, b"{}"),
        })

    def test_repeated_runs_and_frozen_span(self):
        raw = b'{"a":[1,2]}'
        self.assertEqual(parse_fields(raw), parse_fields(raw))
        self.assertEqual(parse_fields(raw)[0], FieldSpan("", "object", 0, len(raw)))
        with self.assertRaises(FrozenInstanceError):
            parse_fields(raw)[0].byte_start = 1

    def test_pointer_rfc6901_examples_and_literal_percent_keys(self):
        document = {
            "foo": ["bar", "baz"], "": 0, "a/b": 1, "c%d": 2, "e^f": 3,
            "g|h": 4, "i\\j": 5, 'k"l': 6, " ": 7, "m~n": 8,
            "~1": 9, "%2F": 10, "\0": 11,
        }
        self.assertIs(resolve_pointer(document, ""), document)
        expected = {"/foo": ["bar", "baz"], "/foo/0": "bar", "/": 0,
                    "/a~1b": 1, "/c%d": 2, "/e^f": 3, "/g|h": 4,
                    "/i\\j": 5, '/k"l': 6, "/ ": 7, "/m~0n": 8,
                    "/~01": 9, "/%2F": 10, "/\0": 11}
        for pointer, value in expected.items():
            with self.subTest(pointer=pointer):
                self.assertEqual(resolve_pointer(document, pointer), value)

    def test_pointer_uses_container_type_for_numeric_and_empty_keys(self):
        document = {"0": {"01": {"-": {"": "value"}}}, "a": [{"0": "array"}]}
        self.assertEqual(resolve_pointer(document, "/0/01/-/"), "value")
        self.assertEqual(resolve_pointer(document, "/a/0/0"), "array")
        for scalar in (None, True, 42, "text"):
            self.assertIs(resolve_pointer(scalar, ""), scalar)

    def test_invalid_pointers_and_array_indices_raise_custom_error(self):
        document = {"array": [0], "scalar": "text"}
        pointers = [None, 0, b"", "#", "#/array/0", "array", "/~", "/~2",
                    "/~00~", "/missing", "/scalar/0", "/array/-", "/array/-1",
                    "/array/+0", "/array/00", "/array/01", "/array/1",
                    "/array/", "/array/0.0", "/array/ 0", "/array/０",
                    "/array/١", "/array/" + "9" * 5000, "/\ud800"]
        for pointer in pointers:
            with self.subTest(pointer=repr(pointer)[:80]):
                with self.assertRaises(JsonFieldError):
                    resolve_pointer(document, pointer)
        with self.assertRaises(JsonFieldError):
            resolve_pointer([], "/0")

    def test_duplicate_decoded_keys_are_rejected_at_any_depth(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":1,"\\u0061":2}',
                    b'{"x":{"":0,"":1}}', b'[{"/":1,"\\/":2}]',
                    '{"😀":0,"\\ud83d\\ude00":1}'.encode()):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(JsonFieldError, "Duplicate"):
                    parse_fields(raw)
        # Identical keys in different objects are distinct pointers.
        self.assertEqual(len(parse_fields(b'[{"a":1},{"a":2}]')), 5)

    def test_invalid_json_and_extra_content_are_rejected(self):
        cases = [b"", b" \r\n", b"\xef\xbb\xbf", b"{", b"[", b"}", b"]",
                 b'{"a" 1}', b'{"a":}', b"{a:1}", b'{"a":1,}', b"[1,]",
                 b"[,1]", b"[1 2]", b"[truefalse]", b"true false", b"{}[]",
                 b"/*comment*/{}", b"{} //comment", b"True", b"undefined",
                 b"+1", b"01", b"-01", b"-", b".1", b"1.", b"1e", b"1e+",
                 b'"unterminated', b'"ends with slash\\', b'"bad\\x20"',
                 b'"bad\\u12"', b'"bad\\uZZZZ"', b'"raw\nnewline"', b'"\0"',
                 b"\v{}", b"\f{}", b" \xef\xbb\xbf{}", b"{}\xef\xbb\xbf"]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(JsonFieldError):
                    parse_fields(raw)

    def test_nonfinite_and_overflow_numbers_are_rejected(self):
        # Overflow literals such as 1e9999 have valid JSON syntax, but cannot be
        # represented as finite floats by the supported standard JSON decoder.
        for raw in (b"NaN", b"Infinity", b"-Infinity", b"[NaN]",
                    b'{"n":Infinity}', b"1e9999", b"-1e9999"):
            with self.subTest(raw=raw):
                with self.assertRaises(JsonFieldError):
                    parse_fields(raw)
        self.assertEqual(parse_fields(b"1e308")[0].json_type, "number")

    def test_invalid_utf8_and_unpaired_surrogates_are_rejected(self):
        cases = [b'"\xff"', b'"\xc0\xaf"', b'"\xed\xa0\x80"',
                 b'"\xf0\x9f"', b'"\\ud800"', b'"\\udfff"',
                 b'"\\ud800x\\udc00"', b'"\\udc00\\ud800"', b'{"\\ud800":0}',
                 b"\xff{}", '{}\u00a0'.encode(), "{}".encode("utf-16")]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(JsonFieldError):
                    parse_fields(raw)
        self.assert_nodes(b'"\\ud800\\udc00"', {"": ("string", "𐀀", b'"\\ud800\\udc00"')})

    def test_depth_errors_and_wrong_input_type_are_custom_errors(self):
        count = sys.getrecursionlimit() + 100
        with self.assertRaises(JsonFieldError):
            parse_fields(b"[" * count + b"0" + b"]" * count)
        for value in ("{}", bytearray(b"{}"), None, 1):
            with self.subTest(value=value):
                with self.assertRaises(JsonFieldError):
                    parse_fields(value)


if __name__ == "__main__":
    unittest.main()
