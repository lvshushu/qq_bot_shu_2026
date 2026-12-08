# -*- coding: utf-8 -*-
import json
import os
import tempfile
import unittest

from core.dice.commands import parse_command
from core.dice.expr import DiceError
from core.dice.roller import FakeRoller
from services.dice_service import DiceService
from services.dice_types import DiceSilent


class DiceServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = DiceService(data_dir=self.tmp.name, roller=FakeRoller([]))
        self.group_id = 2001
        self.uid = 1001

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, raw, *, scope="group", uid=None, gid=None,
                admin=True, whitelist=True, name="A", rolls=None):
        self.service.roller = FakeRoller(rolls or [])
        parsed = parse_command(raw, 999)
        return self.service.handle_command(
            parsed, scope=scope, user_id=uid or self.uid,
            display_name=name,
            group_id=(gid if gid is not None else self.group_id)
            if scope == "group" else None,
            whitelist_allowed=whitelist, is_admin=admin)

    def test_whitelist_and_permissions(self):
        for raw in (".bot", ".r 1d6", ".bot on", ".help"):
            with self.subTest(raw=raw):
                with self.assertRaises(DiceSilent):
                    self.run_cmd(raw, whitelist=False)
        self.run_cmd(".bot on", whitelist=True)
        self.assertTrue(self.service.is_enabled(self.group_id))
        with self.assertRaises(DiceError):
            self.run_cmd(".bot off", admin=False)
        self.run_cmd(".bot off", admin=True)
        self.assertFalse(self.service.is_enabled(self.group_id))

    def test_st_check_and_san(self):
        self.run_cmd(".bot on")
        result = self.run_cmd(
            ".st 力量50 敏捷60 侦查40 理智60 生命10")
        self.assertIn("已录入 5 条数据", result.text)
        result = self.run_cmd(".ra 侦查", rolls=[15])
        self.assertIn("D100=15/40", result.text)
        self.assertIn("困难成功", result.text)
        result = self.run_cmd(".sc 1/1d4", rolls=[82, 3])
        self.assertIn("60 -> 57", result.text)
        result = self.run_cmd(".st show 理智")
        self.assertIn("理智: 57", result.text)

    def test_sc_success_without_loss(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 理智60")
        result = self.run_cmd(".sc 1", rolls=[30])
        self.assertIn("60 -> 60", result.text)
        self.assertIn("无理智损失", result.text)

    def test_coc_generation(self):
        self.run_cmd(".bot on")
        result = self.run_cmd(".coc", rolls=[3] * 27)
        self.assertIn("HP:9", result.text)
        self.assertIn("360/405", result.text)
        with self.assertRaises(DiceError):
            self.run_cmd(".coc abc")
        with self.assertRaises(DiceError):
            self.run_cmd(".coc 6")

    def test_check_aliases_and_rulebook(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        result = self.run_cmd(".rb 2 侦查", rolls=[51, 10, 2])
        self.assertIn("b2=1/40", result.text)
        self.assertIn("大成功", result.text)
        result = self.run_cmd(".ra 侦查99", rolls=[30])
        self.assertIn("D100=30/99", result.text)
        self.assertIn("困难成功", result.text)
        self.run_cmd(".setcoc 2")
        result = self.run_cmd(".ra 侦查", rolls=[3])
        self.assertIn("大成功", result.text)
        result = self.run_cmd(".rc 侦查", rolls=[3])
        self.assertIn("成功", result.text)
        self.assertNotIn("大成功", result.text)

    def test_pc_show_private_and_group(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        self.run_cmd(".st 侦查70", scope="private", uid=self.uid)
        result = self.run_cmd(".pc show 2001", scope="private", uid=self.uid)
        self.assertIn("侦查: 40", result.text)
        result = self.run_cmd(".pc show", scope="private", uid=self.uid)
        self.assertIn("侦查: 70", result.text)

    def test_no_active_card(self):
        self.run_cmd(".bot on")
        with self.assertRaises(DiceError):
            self.run_cmd(".ra 侦查")

    def test_pc_lifecycle_and_move(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        result = self.run_cmd(".pc list")
        self.assertIn("[active]", result.text)
        self.run_cmd(".pc tear")
        with self.assertRaises(DiceError):
            self.run_cmd(".ra 侦查")
        result = self.run_cmd(".pc show 1")
        self.assertIn("状态: dead", result.text)
        self.run_cmd(".pc new 新调查员")
        result = self.run_cmd(".pc list")
        self.assertIn("[active]", result.text)
        self.run_cmd(".pc move 3001")
        result = self.run_cmd(".pc list")
        self.assertNotIn("新调查员", result.text)
        result = self.run_cmd(".pc list", scope="private", uid=self.uid)
        self.assertIn("群 2001", result.text)
        self.assertIn("群 3001", result.text)
        self.assertIn("新调查员", result.text)

    def test_pc_move_target_conflict(self):
        self.run_cmd(".bot on")
        self.run_cmd(".bot on", gid=3001)
        self.run_cmd(".st 侦查40")
        self.run_cmd(".st 侦查50", gid=3001, name="B")
        with self.assertRaises(DiceError):
            self.run_cmd(".pc move 3001")

    def test_rav_and_hidden_check(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        self.run_cmd(".st 侦查80", uid=1002, name="B")
        result = self.run_cmd(".rav 侦查 @1002", rolls=[15, 65])
        self.assertIn("A 胜出", result.text)
        result = self.run_cmd(".rah 侦查", rolls=[15])
        self.assertEqual(result.text, "已进行暗中检定。")
        self.assertIn("D100=15/40", result.private_text)

    def test_log_lifecycle(self):
        self.run_cmd(".bot on")
        self.run_cmd(".log new 测试团")
        self.service.observe_message(
            self.group_id, self.uid, "A", "我推开门", 1)
        self.run_cmd(".r 1d6", rolls=[4])
        self.run_cmd(".log off")
        self.service.observe_message(
            self.group_id, self.uid, "A", "暂停时不应记录", 2)
        self.run_cmd(".log on")
        result = self.run_cmd(".log end")
        self.assertIn("日志已结束", result.text)
        state = self.service.storage.group_state(self.group_id)
        self.assertIsNone(state["log_current"])
        log_dir = os.path.join(self.tmp.name, "logs", str(self.group_id))
        files = [name for name in os.listdir(log_dir) if name.endswith(".jsonl")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(log_dir, files[0]), "r", encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        texts = [line["text"] for line in lines]
        self.assertIn("我推开门", texts)
        self.assertNotIn("暂停时不应记录", texts)
        self.assertTrue(any(line["kind"] == "dice" for line in lines))

    def test_private_card_independent(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        self.run_cmd(".st 侦查70", scope="private", uid=self.uid)
        group_card = self.service._active_or_error("group", self.group_id, self.uid)
        private_card = self.service._active_or_error("private", self.uid, self.uid)
        self.assertEqual(group_card["attributes"]["侦查"], 40)
        self.assertEqual(private_card["attributes"]["侦查"], 70)

    def test_card_and_log_survive_restart(self):
        self.run_cmd(".bot on")
        self.run_cmd(".st 侦查40")
        self.run_cmd(".log new 测试团")
        self.service.observe_message(
            self.group_id, self.uid, "A", "重启前", 1)
        restarted = DiceService(
            data_dir=self.tmp.name, roller=FakeRoller([]))
        card = restarted._active_or_error("group", self.group_id, self.uid)
        self.assertEqual(card["attributes"]["侦查"], 40)
        restarted.observe_message(
            self.group_id, self.uid, "A", "重启后", 2)
        meta = restarted.storage.load_log_meta(
            self.group_id, restarted.storage.group_state(self.group_id)["log_current"])
        self.assertGreaterEqual(meta["entry_count"], 3)
        log_path = restarted.storage.log_file_path(self.group_id, meta["log_id"])
        with open(log_path, "r", encoding="utf-8") as handle:
            texts = [json.loads(line)["text"] for line in handle if line.strip()]
        self.assertIn("重启前", texts)
        self.assertIn("重启后", texts)


if __name__ == "__main__":
    unittest.main()
