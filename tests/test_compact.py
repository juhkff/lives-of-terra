"""Reading conversion behavior and lossless physical source mapping."""

import json
from pathlib import Path
import unittest

from lot.compact import VERSION, convert_story


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/source/ArknightsGameData"
SAMPLES = {
    "zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt": 147,
    "zh_CN/gamedata/story/activities/a001/level_a001_01_beg.txt": 272,
    "zh_CN/gamedata/story/obt/memory/story_12fce_1_1.txt": 294,
}


class SourceMappingAssertions:
    def assert_source_mapping(self, raw, result):
        segments = result["segments"]
        self.assertEqual(b"".join(item["raw_text"].encode("utf-8") for item in segments), raw)
        cursor = 0
        next_line = 1
        for item in segments:
            self.assertEqual(item["byte_start"], cursor)
            self.assertGreater(item["byte_end"], cursor)
            self.assertEqual(item["raw_text"].encode("utf-8"), raw[cursor:item["byte_end"]])
            self.assertEqual(item["line_start"], next_line)
            self.assertGreaterEqual(item["line_end"], item["line_start"])
            self.assertIsInstance(item["rule"], str)
            self.assertTrue(item["rule"])
            self.assertTrue(all(isinstance(k, str) and isinstance(v, str)
                                for k, v in item["attributes"].items()))
            self.assertIn(item["kind"], {
                "dialogue", "text", "choice", "condition", "cue", "folded", "unknown", "blank",
            })
            if item["kind"] == "dialogue":
                self.assertIsInstance(item["speaker"], str)
            cursor = item["byte_end"]
            next_line = item["line_end"] + 1
        self.assertEqual(cursor, len(raw))
        self.assertEqual(result["stats"]["source_lines"], next_line - 1)
        self.assertEqual(result["stats"]["source_chars"], len(raw.decode("utf-8")))
        self.assertEqual(result["stats"]["reading_chars"], sum(len(s["text"]) for s in segments))
        for kind in ("folded", "unknown"):
            self.assertEqual(result["stats"][f"{kind}_lines"], sum(
                s["line_end"] - s["line_start"] + 1 for s in segments if s["kind"] == kind
            ))


class CompactTests(SourceMappingAssertions, unittest.TestCase):
    def convert(self, text):
        raw = text.encode("utf-8")
        result = convert_story(raw)
        self.assert_source_mapping(raw, result)
        return result

    def test_empty_input_has_no_synthetic_line(self):
        result = self.convert("")
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(VERSION, "compact-sample-v1")
        self.assertEqual(result["segments"], [])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["stats"], {
            "source_lines": 0, "source_chars": 0, "reading_chars": 0,
            "folded_lines": 0, "unknown_lines": 0,
        })

    def test_utf8_byte_offsets_crlf_cr_lf_and_terminal_newline(self):
        result = self.convert('甲\r\n[name="乙"]丙\r\n\r丁\n')
        self.assertEqual([s["text"] for s in result["segments"]], ["甲", "丙", "", "丁"])
        self.assertEqual([(s["byte_start"], s["byte_end"]) for s in result["segments"]],
                         [(0, 5), (5, 22), (22, 23), (23, 27)])
        self.assertEqual(result["stats"]["source_lines"], 4)

    def test_bom_is_preserved_in_raw_and_not_confused_with_name(self):
        result = self.convert('\ufeff[name="阿米娅"]  Dr.{@nickname}\r\n\r\n尾行')
        first = result["segments"][0]
        self.assertEqual(first["kind"], "dialogue")
        self.assertEqual(first["speaker"], "阿米娅")
        self.assertEqual(first["text"], "  Dr.{@nickname}")
        self.assertTrue(first["raw_text"].startswith("\ufeff"))
        self.assertEqual(result["stats"]["source_lines"], 3)
        self.assertEqual(self.convert("\ufeff")["segments"][0]["kind"], "blank")

    def test_name_single_quotes_case_whitespace_and_extra_attributes(self):
        result = self.convert(" \t[NaMe = ' ？？？ ', Voice = 'a,b]c', flag=true]  正文  \n")
        segment = result["segments"][0]
        self.assertEqual(segment["kind"], "dialogue")
        self.assertEqual(segment["speaker"], " ？？？ ")
        self.assertEqual(segment["text"], "  正文  ")
        self.assertEqual(segment["attributes"], {"NaMe": " ？？？ ", "Voice": "a,b]c", "flag": "true"})
        self.assertFalse(result["warnings"])

    def test_name_double_quotes_do_not_end_on_quoted_brackets_or_commas(self):
        result = self.convert('[name="甲,乙[丙]", extra="it\'s )], fine"]内容')
        segment = result["segments"][0]
        self.assertEqual(segment["speaker"], "甲,乙[丙]")
        self.assertEqual(segment["attributes"]["extra"], "it's )], fine")
        self.assertEqual(segment["text"], "内容")

    def test_duplicate_attributes_are_visible_unknown_even_with_case_variants(self):
        lines = [
            '[name="甲", NAME="乙"]正文',
            '[Character(name="a", Name="b")]',
            '[Background(image="a", image="b")]',
            '[Delay(time=1, Time=2)]',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual([s["kind"] for s in result["segments"]], ["unknown"] * 4)
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertEqual(len(result["warnings"]), 4)
        self.assertTrue(all("重复属性" in warning for warning in result["warnings"]))

    def test_body_format_tags_and_placeholders_are_never_parsed(self):
        body = '  <b>Dr.{@nickname}</b> [color=#ff0]字[/color][未知格式(x="1,2")]  '
        result = self.convert('[name="标签"]' + body)
        self.assertEqual(result["segments"][0]["text"], body)
        self.assertFalse(result["warnings"])

    def test_unsigned_text_is_literal_and_is_not_named_narrator(self):
        lines = ["你不应当跟着我。", "  <b>耳鸣。</b>{@nickname}  ", "天气 \\ 能见度"]
        result = self.convert("\n".join(lines))
        self.assertEqual([s["kind"] for s in result["segments"]], ["text"] * 3)
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertTrue(all("speaker" not in s for s in result["segments"]))

    def test_empty_name_stays_empty_and_character_never_sets_speaker(self):
        result = self.convert('[Character(name="char_220_grani#5",name2="other",focus=2)]\n'
                              '[name="？？？"]是谁？\n[name=""]某村庄\n无署名')
        cue, mystery, unsigned, literal = result["segments"]
        self.assertEqual(cue["kind"], "cue")
        self.assertEqual(cue["attributes"]["focus"], "2")
        self.assertNotIn("speaker", cue)
        self.assertEqual(mystery["speaker"], "？？？")
        self.assertEqual(unsigned["speaker"], "")
        self.assertEqual(literal["kind"], "text")
        self.assertNotIn("speaker", literal)

    def test_choice_values_references_and_uninterpreted_scope_remain_visible(self):
        result = self.convert('[Decision(options="甲[,];乙;{@nickname}", values="1;x;3")]\n'
                              '[Predicate(references="x;3")]\n[name="甲"]回答\n[Predicate(references="")]')
        choice, condition, dialogue, reset = result["segments"]
        self.assertEqual(choice["kind"], "choice")
        for literal in ("甲[,];乙;{@nickname}", "1;x;3", "作用域未解释"):
            self.assertIn(literal, choice["text"])
        self.assertEqual(condition["kind"], "condition")
        self.assertIn("x;3", condition["text"])
        self.assertIn("作用域未解释", condition["text"])
        self.assertNotIn("condition", dialogue)
        self.assertNotIn("references", dialogue["attributes"])
        self.assertEqual(reset["attributes"]["references"], "")
        self.assertIn("作用域未解释", reset["text"])

    def test_missing_choice_or_condition_data_remains_unknown(self):
        result = self.convert('[Decision(options="甲")]\n[Decision(values="1")]\n[Predicate]')
        self.assertEqual(result["stats"]["unknown_lines"], 3)
        self.assertEqual(len(result["warnings"]), 3)

    def test_uninterpreted_extra_choice_and_condition_parameters_remain_unknown(self):
        lines = [
            '[Decision(options="甲",values="1", mode="future")]',
            '[Predicate(references="1", operator="not")]',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual([s["kind"] for s in result["segments"]], ["unknown", "unknown"])
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertTrue(all("附加参数语义未解释" in warning for warning in result["warnings"]))

    def test_unknown_first_line_retains_bom_as_well_as_original_syntax(self):
        original = '\ufeff[Future(key="value")]正文'
        result = self.convert(original + "\r\n")
        self.assertEqual(result["segments"][0]["kind"], "unknown")
        self.assertEqual(result["segments"][0]["text"], original)

    def test_cues_keep_resource_ids_and_character_focus_without_inference(self):
        result = self.convert('[bAcKgRoUnD(image="bg_cher_1", x=1)]\n'
                              '[Character(Name="char_002_amiya", Name2="avg_npc", Focus=2)]\n'
                              '[Image(image="a,b]c")]\n[PlayMusic(intro="$intro",key="$loop")]\n'
                              '[stopMusic(fadetime=2)]\n[PlaySound(key="$sound")]\n[StopSound]\n'
                              '[CameraShake(duration=1)]\n[ImageTween(xTo=-20)]\n'
                              '[showitem(image="item_1")]\n[hideitem]')
        self.assertTrue(all(s["kind"] == "cue" for s in result["segments"]))
        background, character, image, music = result["segments"][:4]
        self.assertEqual(background["text"], "〔背景资源：image=bg_cher_1〕")
        self.assertEqual(background["attributes"]["x"], "1")
        self.assertEqual(character["text"], "〔立绘资源：name=char_002_amiya，name2=avg_npc，focus=2〕")
        self.assertEqual(image["text"], "〔图像资源：image=a,b]c〕")
        self.assertEqual(music["text"], "〔音乐资源：intro=$intro，key=$loop〕")
        self.assertFalse(result["warnings"])

    def test_unknown_cue_parameters_are_visible_instead_of_hidden_in_metadata(self):
        lines = ['[Character(name="known",Future="story")]',
                 '[Background(image="known",Future="story")]',
                 '[CameraShake(Future="story")]',
                 '[Character(name="known",fedetime=1)]']
        result = self.convert("\n".join(lines))
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertTrue(all(s["kind"] == "unknown" for s in result["segments"]))
        self.assertEqual(len(result["warnings"]), len(lines))
        self.assertTrue(all("未解释参数" in warning for warning in result["warnings"]))

    def test_only_whitelisted_playback_forms_are_folded(self):
        lines = [
            '[HEADER(key="title_test",is_skippable=true,fit_mode="BLACK_MASK")]',
            '[Dialog]', '[Dialog(fadetime=0)]', '[Delay(time=1.5)]',
            '[Blocker(a=1, initr=2, r=0, fadetime=0.2, block=true)]',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual(result["stats"]["folded_lines"], len(lines))
        self.assertTrue(all(s["text"].startswith("〔折叠：") for s in result["segments"]))
        self.assertFalse(result["warnings"])

    def test_unfamiliar_or_mistyped_playback_attributes_are_not_folded(self):
        lines = [
            '[Delay]', '[Delay(time="later")]', '[Delay(time=-1)]', '[Delay(time=1, extra=true)]',
            '[Dialog(fadetime="bad")]', '[Dialog(text="故事")]', '[Blocker(block=maybe)]',
            '[Blocker(fadetime=-1)]', '[Blocker(unknown=1)]',
            '[HEADER(key="title",is_skippable=true,fit_mode="NEW_MODE")]',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual(result["stats"]["folded_lines"], 0)
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertEqual(result["stats"]["unknown_lines"], len(lines))

    def test_known_tags_with_trailing_prose_or_second_tag_keep_entire_line(self):
        lines = [
            '[HEADER(key="title_test",is_skippable=true,fit_mode="BLACK_MASK")] 第一关（前）',
            '[Background(image="bg")]正文', '[Delay(time=1)]正文',
            '[Dialog][name="甲"]内容', '[Predicate(references="1")]正文',
            '[Decision(options="甲",values="1")]正文',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual([s["kind"] for s in result["segments"]], ["unknown"] * len(lines))
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertTrue(all("指令后有正文" in warning for warning in result["warnings"]))

    def test_unknown_malformed_and_unsupported_escape_lines_are_visible(self):
        lines = [
            '[Future(key="v")]标题', '[name="未闭合]正文', '[name="甲" extra=1]正文',
            '[name=unquoted]正文', '[name="甲",]正文', '[name="甲"',
            '[Background(image="a\\b")]', '[name="a\\\"b"]正文',
            '[Delay(time=1)', '[Delay(time=)]', '[Delay(time=1,)]', '[',
            '[color=#ff0]原格式[/color]',
        ]
        result = self.convert("\n".join(lines))
        self.assertEqual([s["text"] for s in result["segments"]], lines)
        self.assertEqual([s["kind"] for s in result["segments"]], ["unknown"] * len(lines))
        self.assertEqual(len(result["warnings"]), len(lines))
        self.assertTrue(any("不支持属性中的转义" in warning for warning in result["warnings"]))

    def test_blank_lines_and_folded_commands_never_lose_or_mix_sources(self):
        result = self.convert('[Dialog]\r\n\r\n \t\r[Delay(time=1)]\n\n尾')
        self.assertEqual([s["kind"] for s in result["segments"]],
                         ["folded", "blank", "blank", "folded", "blank", "text"])
        self.assertEqual(result["stats"]["source_lines"], 6)
        self.assertEqual(result["stats"]["folded_lines"], 2)

    def test_nonphysical_unicode_line_separators_are_body_data(self):
        result = self.convert("甲\u2028乙\v丙\f丁\u0085戊")
        self.assertEqual(result["stats"]["source_lines"], 1)
        self.assertEqual(result["segments"][0]["text"], "甲\u2028乙\v丙\f丁\u0085戊")

    def test_output_and_warning_order_are_repeatable(self):
        raw = ('\ufeff[name="甲"]{@nickname}\r\n[Unknown]\r[Delay(time=1)]\n'
               '[Character(Name="x", Focus=1)]').encode("utf-8")
        first = convert_story(raw)
        second = convert_story(raw)
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, ensure_ascii=False), json.dumps(second, ensure_ascii=False))

    def test_invalid_utf8_is_rejected_without_lossy_replacement(self):
        with self.assertRaises(UnicodeDecodeError):
            convert_story(b'[name="x"]\xff')


@unittest.skipUnless(all((SOURCE / path).is_file() for path in SAMPLES),
                     "fixed local story samples absent; no automatic download")
class CompactSamplesTests(SourceMappingAssertions, unittest.TestCase):
    def sample(self, path):
        raw = (SOURCE / path).read_bytes()
        result = convert_story(raw)
        self.assert_source_mapping(raw, result)
        self.assertEqual(result, convert_story(raw))
        self.assertEqual(result["stats"]["source_lines"], SAMPLES[path])
        self.assertLess(result["stats"]["reading_chars"], result["stats"]["source_chars"])
        return result, {s["line_start"]: s for s in result["segments"]}

    def test_main_story_names_nickname_choice_and_references(self):
        result, lines = self.sample("zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt")
        self.assertEqual(lines[9]["speaker"], "杜宾")
        self.assertEqual(lines[30]["speaker"], "阿米娅")
        self.assertIn("Dr.{@nickname}", lines[118]["text"])
        self.assertEqual(lines[106]["attributes"]["name2"], "char_130_doberm_ex")
        self.assertIn("focus=1", lines[106]["text"])
        self.assertEqual(lines[120]["kind"], "choice")
        self.assertIn("早就该交给我了！;……;简单，我会轻松解决的。", lines[120]["text"])
        self.assertIn("1;2;3", lines[121]["text"])
        self.assertEqual(result["stats"]["unknown_lines"], 0)

    def test_activity_title_empty_name_and_mystery_identity(self):
        result, lines = self.sample("zh_CN/gamedata/story/activities/a001/level_a001_01_beg.txt")
        self.assertEqual(lines[1]["kind"], "unknown")
        self.assertIn("第一关（前）", lines[1]["text"])
        self.assertEqual(lines[88]["speaker"], "？？？")
        self.assertEqual(lines[128]["speaker"], "")
        self.assertEqual(lines[128]["text"], "   晴 \\ 能见度 14公里 ")
        self.assertEqual(lines[240]["kind"], "cue")
        self.assertIn("item_act1_1", lines[240]["text"])
        self.assertEqual(lines[32]["kind"], "unknown")
        self.assertIn("fedetime=1", lines[32]["text"])
        self.assertEqual(result["stats"]["unknown_lines"], 2)

    def test_memory_unsigned_text_and_changing_literal_labels(self):
        result, lines = self.sample("zh_CN/gamedata/story/obt/memory/story_12fce_1_1.txt")
        for number in (6, 7, 8, 223, 224, 225, 227, 228, 244):
            self.assertEqual(lines[number]["kind"], "text")
            self.assertNotIn("speaker", lines[number])
        self.assertEqual(lines[6]["text"], "你不应当跟着我。")
        self.assertEqual(lines[9]["speaker"], "？？？")
        self.assertEqual(lines[131]["speaker"], "46A")
        self.assertEqual(lines[254]["speaker"], "12F")
        self.assertEqual(result["stats"]["unknown_lines"], 0)


class PlaybackRuleTests(unittest.TestCase):
    def test_charslot_keeps_all_four_literal_attributes_and_never_sets_speaker(self):
        raw = ('[Charslot(Slot="L",Name="AVG_resource#1 $1 ",Focus="l,r",Duration=0)]\n'
               '[name="戍卫队成员A"]不是同一个人。\n'
               '[charslot]\n'
               '[charslot(slot="R",name="AVG_resource#1 $1 ")]\n'
               '[name="戍卫队成员B"]也不能按资源合并。\n').encode()
        report = convert_story(raw)
        first = report["segments"][0]
        self.assertEqual(first["attributes"], {"Slot": "L", "Name": "AVG_resource#1 $1 ",
                                               "Focus": "l,r", "Duration": "0"})
        for index in (0, 2, 3):
            segment = report["segments"][index]
            self.assertEqual(segment["kind"], "cue")
            self.assertNotIn("speaker", segment)
            self.assertTrue(all(value in segment["text"] for value in segment["attributes"].values()))
        self.assertEqual(report["segments"][1]["speaker"], "戍卫队成员A")
        self.assertEqual(report["segments"][4]["speaker"], "戍卫队成员B")
        self.assertEqual("".join(s["raw_text"] for s in report["segments"]).encode(), raw)

    def test_charslot_empty_resource_and_focus_preserve_values_without_reset_inference(self):
        for line in ('[charslot]', '[charslot(name="",focus="")]',
                     '[charslot(slot="middle",focus="none")]', '[charslot(focus=false)]'):
            with self.subTest(line=line):
                segment = convert_story(line.encode())["segments"][0]
                self.assertEqual(segment["kind"], "cue")
                self.assertNotIn("speaker", segment)
                for forbidden in ("清空", "关闭", "清除", "退场"):
                    self.assertNotIn(forbidden, segment["text"])
        empty = convert_story(b'[charslot(name="",focus="")]')["segments"][0]
        self.assertEqual(empty["attributes"], {"name": "", "focus": ""})

    def test_charslot_unfamiliar_actions_positions_typos_or_broken_syntax_remain_unknown(self):
        cases = ('[charslot(slot="m",name="resource",action="appear")]',
                 '[charslot(slot="m",posTo="1,2")]', '[charslot(foucs="m")]',
                 '[charslot(duraiton=1)]', '[charslot(focus="all",Focus="m")]',
                 '[charslot(slot="m",name="resource",)]',
                 '[charslot(slot="m",name="resource")]已改', r'[charslot(name="r\n")]',
                 '[charslot(slot="m")][name="甲"]正文')
        for line in cases:
            with self.subTest(line=line):
                report = convert_story((line + '\n').encode())
                self.assertEqual(report["segments"][0]["kind"], "unknown")
                self.assertEqual(report["segments"][0]["text"], line)
                self.assertEqual(len(report["warnings"]), 1)

    def test_subtitle_keeps_literal_body_without_speaker_or_branch_execution(self):
        body = '  <i>不是事实，也不能确定</i>，[方括号] &amp; ♪  '
        raw = ('[Predicate(references="1;2")]\r\n'
               f'[SuBtItLe(TeXt="{body}",hidelog=true,duration=0,multi=true)]\r\n'
               '[name="？？？"]不知道。\r\n').encode()
        report = convert_story(raw)
        subtitle = report["segments"][1]
        self.assertEqual(subtitle["kind"], "text")
        self.assertEqual(subtitle["text"], body)
        self.assertEqual(subtitle["attributes"]["TeXt"], body)
        self.assertEqual(subtitle["attributes"]["hidelog"], "true")
        self.assertNotIn("speaker", subtitle)
        self.assertEqual(report["segments"][0]["kind"], "condition")
        self.assertEqual(report["segments"][2]["speaker"], "？？？")
        self.assertEqual("".join(s["raw_text"] for s in report["segments"]).encode(), raw)

    def test_subtitle_empty_and_missing_text_never_invent_body_or_clearing(self):
        cases = ('[Subtitle]', '[subtitle(text="")]', '[Subtitle(fadetime=1)]',
                 '[Subtitle(afrom=1,ato=0,duration=2)]')
        for line in cases:
            with self.subTest(line=line):
                segment = convert_story((line + '\n').encode())["segments"][0]
                self.assertEqual(segment["kind"], "cue")
                self.assertNotIn("清除", segment["text"])
                self.assertNotIn("关闭", segment["text"])
                self.assertEqual(segment["raw_text"], line + '\n')
        empty = convert_story(b'[Subtitle(text="")]')["segments"][0]
        self.assertEqual(empty["attributes"], {"text": ""})

    def test_subtitle_unsupported_forms_keep_complete_visible_source(self):
        cases = (r'[Subtitle(text="一\n二")]', '[Subtitle(text="正文",Future="story")]',
                 '[Subtitle(text="正文",x=1,X=2)]', '[Subtitle(text="正文")]尾文',
                 '[Subtitle(text="缺尾引号)]', '[Subtitle(text=unquoted)]')
        for line in cases:
            with self.subTest(line=line):
                report = convert_story((line + '\n').encode())
                self.assertEqual(report["segments"][0]["kind"], "unknown")
                self.assertEqual(report["segments"][0]["text"], line)
                self.assertEqual(len(report["warnings"]), 1)


if __name__ == "__main__":
    unittest.main()
