# -*- coding: utf-8 -*-
import unittest

from core import sticker


class StickerParseTest(unittest.TestCase):
    def test_emotion(self):
        r = sticker.parse("表情包.开心")
        self.assertTrue(r.ok)
        self.assertEqual(r.action, "make")
        self.assertEqual(r.emotion, "开心")

    def test_alias(self):
        r = sticker.parse("表情包.高兴")
        self.assertEqual(r.emotion, "开心")

    def test_options(self):
        r = sticker.parse("表情包.Q版.配文.上.生气")
        self.assertTrue(r.q_version)
        self.assertTrue(r.caption)
        self.assertEqual(r.position, "top")
        self.assertEqual(r.emotion, "生气")

    def test_caption_text(self):
        r = sticker.parse("表情包.开心.文=嘿嘿")
        self.assertEqual(r.caption_text, "嘿嘿")
        self.assertTrue(r.caption)

    def test_subcommands(self):
        self.assertEqual(sticker.parse("表情包.列表").action, "列表")
        self.assertEqual(sticker.parse("表情包").action, "random")
        self.assertEqual(sticker.parse("普通消息").action, "none")


if __name__ == "__main__":
    unittest.main()
