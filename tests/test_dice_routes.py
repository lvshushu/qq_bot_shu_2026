# -*- coding: utf-8 -*-
import tempfile
import unittest

from core.dice.roller import FakeRoller
from core.feature_registry import MessageContext
from modules import dice_routes
from services.dice_service import DiceService, set_dice_service


class FakeBS:
    def __init__(self):
        self.group_messages = []
        self.private_messages = []

    def message_chain_make(self, text):
        return {"text": text}

    async def sendmessage_group_async(self, group_id, chain):
        self.group_messages.append((group_id, chain["text"]))

    async def sendmeassage_friend_async(self, user_id, chain):
        self.private_messages.append((user_id, chain["text"]))


def make_ctx(raw, *, whitelist=True, role="admin", user_id=1001,
             group_id=2001):
    data = {
        "sender": {"role": role, "nickname": "A"},
        "message_id": 1,
    }
    config = {"功能": {"骰娘": [group_id] if whitelist else []}}
    return MessageContext(
        data=data, config=config, chat_type="group", chat_id=group_id,
        user_id=user_id, raw_message=raw, raw_message_list=raw.split("."),
        b_s=FakeBS(), logger=None, bot_qq=999)


class DiceRoutesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = DiceService(
            data_dir=self.tmp.name, roller=FakeRoller([]))
        set_dice_service(self.service)

    def tearDown(self):
        set_dice_service(None)
        self.tmp.cleanup()

    async def test_group_command_and_private_message(self):
        ctx = make_ctx(".bot on")
        self.service.roller = FakeRoller([])
        self.assertTrue(await dice_routes.handle_group_command(ctx))
        self.service.roller = FakeRoller([4])
        ctx = make_ctx(".rh 1d6")
        self.assertTrue(await dice_routes.handle_group_command(ctx))
        self.assertEqual(ctx.b_s.group_messages[0][1], "命运正在低语！")
        self.assertIn("1d6", ctx.b_s.private_messages[0][1])

    async def test_whitelist_absent_is_silent(self):
        for raw in (".r 1d6", ".bot on", ".help", "骰娘.帮助", ".unknown"):
            ctx = make_ctx(raw, whitelist=False)
            self.service.roller = FakeRoller([4])
            self.assertFalse(await dice_routes.handle_group_command(ctx))
            self.assertEqual(ctx.b_s.group_messages, [])
            self.assertEqual(ctx.b_s.private_messages, [])

    async def test_runtime_disabled_still_reports(self):
        ctx = make_ctx(".r 1d6", whitelist=True)
        self.service.roller = FakeRoller([4])
        self.assertTrue(await dice_routes.handle_group_command(ctx))
        self.assertIn("骰娘未启用", ctx.b_s.group_messages[0][1])

    async def test_bot_off_permission(self):
        ctx = make_ctx(".bot on")
        await dice_routes.handle_group_command(ctx)
        ctx = make_ctx(".bot off", role="member")
        await dice_routes.handle_group_command(ctx)
        self.assertIn("需要群管理员或骰主权限", ctx.b_s.group_messages[0][1])

    async def test_private_command(self):
        ctx = MessageContext(
            data={"sender": {"nickname": "A"}},
            config={}, chat_type="private", chat_id=1001, user_id=1001,
            raw_message=".r 1d6", raw_message_list=[".r 1d6"],
            b_s=FakeBS(), logger=None, bot_qq=999)
        self.service.roller = FakeRoller([4])
        self.assertTrue(await dice_routes.handle_private_command(ctx))
        self.assertIn("1d6", ctx.b_s.private_messages[0][1])

    async def test_existing_commands_not_claimed(self):
        for raw in ("画.帮助", "梗图.帮助", "今日运势", "鼠哥菜单",
                    "启用功能.骰娘"):
            ctx = make_ctx(raw)
            self.assertFalse(await dice_routes.handle_group_command(ctx))

    async def test_help_available_after_whitelist(self):
        ctx = make_ctx("骰娘.帮助", whitelist=True)
        self.assertTrue(await dice_routes.handle_group_command(ctx))
        self.assertIn("骰娘指令目录", ctx.b_s.group_messages[0][1])


if __name__ == "__main__":
    unittest.main()
