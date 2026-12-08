# -*- coding: utf-8 -*-
import unittest

from core import meme


class MemeParseTest(unittest.TestCase):
    def req(self, text, at=None, sender=None, is_group=True):
        return meme.parse(text, at_qq=at, sender_qq=sender, is_group=is_group)

    def test_bare_group_requires_at(self):
        r = self.req("摸头", at=None, sender=456, is_group=True)
        self.assertEqual(r.action, "none")
        r = self.req("摸头", at=123, sender=456, is_group=True)
        self.assertEqual(r.action, "make")
        self.assertEqual(r.command, "摸头")
        self.assertEqual(r.target_qq, 123)
        self.assertIsNone(r.target2_qq)

    def test_self_use_needs_prefix(self):
        r = self.req("摸头", None, 456, is_group=False)
        self.assertEqual(r.action, "none")
        r = self.req("梗图.摸头", None, 456, is_group=False)
        self.assertEqual(r.action, "make")
        self.assertEqual(r.target_qq, 456)

    def test_old_aliases_remain(self):
        self.assertEqual(self.req("贴", 123, 456).command, "贴贴")
        self.assertEqual(self.req("蹭", 123, 456).command, "贴贴")
        self.assertEqual(self.req("舔", 123, 456).command, "舔")
        self.assertEqual(self.req("赞我", 123, 456).action, "none")
        self.assertEqual(self.req("打卡", 123, 456).action, "none")

    def test_two_avatar_target_resolution(self):
        r = self.req("亲", 123, 456, is_group=True)
        self.assertEqual(r.action, "make")
        self.assertEqual(r.command, "亲")
        self.assertEqual(r.target_qq, 456)
        self.assertEqual(r.target2_qq, 123)

        r = self.req("梗图.亲 @123456", None, 456, is_group=False)
        self.assertEqual(r.command, "亲")
        self.assertEqual(r.target_qq, 456)
        self.assertEqual(r.target2_qq, 123456)

        r = self.req("梗图.亲", None, 456, is_group=False)
        self.assertEqual(r.target_qq, 456)
        self.assertEqual(r.target2_qq, 456)

    def test_index_and_subcommands(self):
        r = self.req("梗图.丢.2", 123, 456)
        self.assertEqual(r.command, "丢")
        self.assertEqual(r.index, 1)
        self.assertEqual(self.req("梗图.帮助").action, "help")
        self.assertEqual(self.req("梗图.列表").action, "list")
        self.assertEqual(self.req("梗图.不存在").action, "error")

    def test_extract_text_and_at(self):
        data = {"message": [
            {"type": "at", "data": {"qq": "123"}},
            {"type": "text", "data": {"text": " 摸头"}},
        ]}
        text, at = meme.extract_text_and_at(data, "raw")
        self.assertEqual(text, "摸头")
        self.assertEqual(at, 123)

        text, at = meme.extract_text_and_at({}, "[CQ:at,qq=123] 丢.2")
        self.assertEqual(text, "丢.2")
        self.assertEqual(at, 123)


if __name__ == "__main__":
    unittest.main()
