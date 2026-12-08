# -*- coding: utf-8 -*-
import unittest

from core import draw_cmd


class DrawCmdParseTest(unittest.TestCase):
    def test_plain_prompt(self):
        c = draw_cmd.parse("画.猫在窗台")
        self.assertTrue(c.ok)
        self.assertEqual(c.action, "t2i")
        self.assertEqual(c.content, "猫在窗台")
        self.assertEqual(c.count, 1)

    def test_count_style_quality(self):
        c = draw_cmd.parse("画.2 猫", max_images=4)
        self.assertEqual(c.count, 2)
        c = draw_cmd.parse("画.动漫 猫")
        self.assertEqual(c.style, "anime")
        c = draw_cmd.parse("画.质量.极高 猫")
        self.assertEqual(c.quality, "极高")

    def test_subcommands(self):
        self.assertEqual(draw_cmd.parse("画.队列").action, "队列")
        self.assertEqual(draw_cmd.parse("画.帮助").action, "帮助")
        c = draw_cmd.parse("画.取消.abc")
        self.assertEqual(c.action, "取消")
        self.assertEqual(c.cancel_id, "abc")

    def test_modes(self):
        self.assertEqual(draw_cmd.parse("画.改.猫").action, "i2i")
        self.assertEqual(draw_cmd.parse("画.视频.猫").action, "video")
        self.assertEqual(draw_cmd.parse("画.动.猫").action, "i2v")

    def test_not_a_command(self):
        self.assertEqual(draw_cmd.parse("普通消息").action, "none")


if __name__ == "__main__":
    unittest.main()
