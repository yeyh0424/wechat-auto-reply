"""Offline tests for learning the user's voice from exported chats."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import style_profile
from ai_reply import build_messages
from style_profile import Style, mine


TRANSCRIPT = """会话：测试好友
微信号：wxid_test
消息数：9
========================================================

2026-11-15 00:28:02  测试好友: [握手]
2026-11-15 00:28:06  测试好友: 我在思考人生
2026-11-15 00:28:14  测试好友: 你见过人数学考28吗
2026-11-15 00:28:18  我: 看看能不能付款
2026-11-15 00:29:18  我: 你用支付宝
2026-11-15 00:29:24  我: 试试
2026-11-15 00:30:23  我: 行
2026-11-15 00:30:44  测试好友: 欧坤
2026-11-15 00:35:14  我: 可以的
2026-11-15 00:35:46  我: 你数学真的认真学了吗？
"""


class MineTests(unittest.TestCase):
    def write(self, text, name="chat.txt"):
        folder = Path(self.tmp.name)
        (folder / name).write_text(text, encoding="utf-8")
        return folder

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_only_own_lines_are_mined(self):
        folder = self.write(TRANSCRIPT)
        style = mine(folder)
        self.assertEqual(style.count, 6)
        for sample in style.samples:
            self.assertNotIn("我在思考人生", sample)

    def test_media_placeholders_are_counted_not_quoted(self):
        folder = self.write(TRANSCRIPT + "2026-11-15 00:36:00  我: [动画表情]\n")
        style = mine(folder)
        self.assertEqual(style.media_count, 1)
        self.assertFalse(any("动画表情" in s for s in style.samples))

    def test_guide_reports_short_lengths(self):
        style = mine(self.write(TRANSCRIPT))
        self.assertIn("中位數", style.guide)
        self.assertIn("字", style.guide)

    def test_zero_emoji_history_bans_emoji(self):
        style = mine(self.write(TRANSCRIPT))
        self.assertIn("不要加 emoji", style.guide)

    def test_links_are_ignored(self):
        folder = self.write(TRANSCRIPT + "2026-11-15 01:00:00  我: https://example.test/x\n")
        style = mine(folder)
        self.assertFalse(any("example.test" in s for s in style.samples))

    def test_mention_prefix_is_stripped(self):
        folder = self.write(TRANSCRIPT + "2026-11-16 14:35:32  我: @张三 刚才在忙\n")
        style = mine(folder)
        self.assertIn("刚才在忙", style.samples)

    def test_pasted_code_is_not_a_sample(self):
        code = '2026-11-16 22:00:00  我: import random\nfor i in range(N):\n    print(i)\n'
        style = mine(self.write(TRANSCRIPT + code))
        self.assertFalse(any("import" in s for s in style.samples))

    def test_single_character_lines_are_not_samples(self):
        style = mine(self.write(TRANSCRIPT))
        self.assertNotIn("行", style.samples)

    def test_too_few_lines_yields_nothing(self):
        folder = self.write("2026-11-15 00:00:00  我: 行\n2026-11-15 00:00:01  我: 好\n")
        self.assertFalse(mine(folder))

    def test_missing_directory_is_safe(self):
        self.assertFalse(mine(Path(self.tmp.name) / "nope"))
        self.assertFalse(mine(None))

    def test_continuation_lines_are_joined(self):
        text = ("会话：x\n\n2026-11-09 04:39:31  我: 我觉得\n"
                "以我的聊天水平，一直单身不是问题\n")
        style = mine(self.write(text * 6))
        self.assertTrue(any("一直单身" in s for s in style.samples))

    def test_emoji_in_a_message_does_not_corrupt_counts(self):
        folder = self.write(TRANSCRIPT + "2026-11-18 04:35:00  🍀: @我 板板\n"
                                        "2026-11-18 04:35:10  我: 微信\n")
        style = mine(folder)
        self.assertIn("不要加 emoji", style.guide)


class StylePromptTests(unittest.TestCase):
    def style(self):
        return Style(guide="說短話", samples=["可以", "那沒招了"], count=9)

    def test_style_goes_into_system_prompt(self):
        messages = build_messages("", "在嗎", [], 40, self.style())
        self.assertIn("說短話", messages[0]["content"])

    def test_samples_never_reach_the_model(self):
        # An 8B model copies any sentence it is shown: with samples in the
        # prompt every reply came back 「在不？」.
        messages = build_messages("", "在嗎", [], 40, self.style())
        self.assertNotIn("那沒招了", messages[0]["content"])
        self.assertFalse(any(m["content"] == "那沒招了" for m in messages))

    def test_no_style_leaves_prompt_unchanged(self):
        messages = build_messages("", "在嗎", [], 40, None)
        self.assertNotIn("說話", messages[0]["content"])

    def test_style_does_not_add_fake_turns(self):
        messages = build_messages("", "在嗎", [], 40, self.style())
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertEqual(messages[-1]["content"], "在嗎")

    def test_style_keeps_history_intact(self):
        messages = build_messages("", "第二句", [(True, "第一句"), (False, "好")],
                                  40, self.style())
        self.assertEqual([m["role"] for m in messages],
                         ["system", "user", "assistant", "user"])


class LoadTests(unittest.TestCase):
    def test_load_or_mine_reads_default_folder_safely(self):
        style = style_profile.load_or_mine(str(Path(tempfile.gettempdir()) / "no-such-dir"))
        self.assertFalse(style)


if __name__ == "__main__":
    unittest.main()
