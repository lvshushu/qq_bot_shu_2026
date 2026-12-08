# -*- coding: utf-8 -*-
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bootstrap


class BootstrapConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.group = self.data / "group"
        self.group.mkdir(parents=True)
        project = Path(bootstrap.__file__).resolve().parent
        shutil.copy(project / "data" / "config.example.json",
                    self.data / "config.example.json")
        shutil.copy(project / "data" / "group" / "config.example.json",
                    self.group / "config.example.json")
        self.patcher = mock.patch.multiple(
            bootstrap,
            ROOT=self.root,
            DATA_DIR=self.data,
            LOG_DIR=self.data / "log",
            CONFIG_PATH=self.data / "config.json",
            CONFIG_EXAMPLE=self.data / "config.example.json",
            GROUP_DIR=self.group,
            GROUP_CONFIG=self.group / "config.json",
            GROUP_EXAMPLE=self.group / "config.example.json",
            ALIAS_CONFIG=self.group / "group_alias.json",
            ALIAS_EXAMPLE=self.group / "group_alias.example.json",
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def _read(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_missing_config_is_generated(self):
        notes = bootstrap.ensure_data_files()
        self.assertTrue(bootstrap.CONFIG_PATH.exists())
        cfg = self._read(bootstrap.CONFIG_PATH)
        self.assertEqual(cfg.get("bot_qq"), 0)
        self.assertTrue(any("config.json" in n for n in notes))

    def test_broken_config_is_backed_up(self):
        bootstrap.CONFIG_PATH.write_text("{broken", encoding="utf-8")
        notes = bootstrap.ensure_data_files()
        backups = list(self.data.glob("config.json.broken_*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{broken")
        self.assertIsInstance(self._read(bootstrap.CONFIG_PATH), dict)
        self.assertTrue(any("无法解析" in n for n in notes))

    def test_group_config_has_no_group_ids(self):
        bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.GROUP_CONFIG)
        for name, groups in cfg.get("功能", {}).items():
            self.assertEqual(groups, [], name)
        self.assertEqual(cfg.get("打卡群"), {})
        self.assertNotIn("extra_sections", cfg.get("菜单", {}))

    def test_alias_generated_empty(self):
        bootstrap.ensure_data_files()
        self.assertEqual(self._read(bootstrap.ALIAS_CONFIG), {})

    def test_wrong_group_types_are_repaired(self):
        bootstrap.GROUP_CONFIG.write_text(
            '{"功能": [1, 2], "打卡群": [123], "like_config": []}',
            encoding="utf-8")
        notes = bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.GROUP_CONFIG)
        self.assertEqual(cfg.get("功能"), {})
        self.assertEqual(cfg.get("打卡群"), {})
        self.assertNotIn("like_config", cfg)
        self.assertTrue(any("字段类型错误" in n for n in notes))

    def test_wrong_config_types_are_repaired(self):
        bootstrap.CONFIG_PATH.write_text(
            '{"logging": [], "draw": "bad", "bot_qq": "abc"}',
            encoding="utf-8")
        notes = bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.CONFIG_PATH)
        self.assertIsInstance(cfg.get("logging"), dict)
        self.assertNotIn("draw", cfg)
        self.assertEqual(cfg.get("bot_qq"), 0)
        self.assertTrue(any("字段类型错误" in n for n in notes))

    def test_ensure_snowluma_without_package_returns_false(self):
        self.assertFalse(bootstrap.ensure_snowluma())
        self.assertFalse((self.root / "snowluma").exists())

    def test_start_snowluma_missing_returns_missing(self):
        with mock.patch.object(bootstrap, "_port_open", return_value=False):
            self.assertEqual(
                bootstrap.start_snowluma(open_browser=False), "missing")

    def test_missing_items_report_core_fields(self):
        bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.CONFIG_PATH)
        names = [name for name, _ in bootstrap.collect_missing_items(cfg)]
        self.assertIn("机器人 QQ", names)
        self.assertIn("deepseek_api_key", names)
        self.assertIn("群功能白名单", names)
        self.assertNotIn("WoD 账号", names)

    def test_wod_enabled_without_auth_warns(self):
        bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.CONFIG_PATH)
        cfg["wod"] = {"enable": True, "auth": {"username": "", "password": "",
                                               "cookie": ""}}
        names = [name for name, _ in bootstrap.collect_missing_items(cfg)]
        self.assertIn("WoD 账号", names)

    def test_discover_bot_qq_writes_value(self):
        bootstrap.ensure_data_files()
        with mock.patch.object(
                bootstrap, "_post_json",
                return_value={"data": {"user_id": 123456, "nickname": "测试"}}):
            result = bootstrap.discover_bot_qq()
        self.assertEqual(result, (123456, "测试"))
        self.assertEqual(self._read(bootstrap.CONFIG_PATH).get("bot_qq"),
                         123456)

    def test_discover_bot_qq_skips_when_configured(self):
        bootstrap.ensure_data_files()
        cfg = self._read(bootstrap.CONFIG_PATH)
        cfg["bot_qq"] = 999
        bootstrap._write_json(bootstrap.CONFIG_PATH, cfg)
        with mock.patch.object(bootstrap, "_post_json") as post:
            result = bootstrap.discover_bot_qq()
        self.assertIsNone(result)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
