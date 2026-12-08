# -*- coding: utf-8 -*-
import unittest

from services import menu_def


class MenuDefTest(unittest.TestCase):
    def test_sections_and_submenus(self):
        menu = menu_def.build_menu(voices=["七七说"], overrides={})
        names = [s["section"] for s in menu["sections"]]
        self.assertIn("梗图", names)
        self.assertGreater(menu_def.command_count(menu), 0)
        self.assertIn("梗图.帮助", menu_def.submenu_commands())

    def test_extra_sections(self):
        menu = menu_def.build_menu(overrides={
            "extra_sections": [{
                "section": "自定义",
                "items": [{"cmd": "示例.指令", "desc": "追加"}],
            }]
        })
        self.assertEqual(menu["sections"][-1]["section"], "自定义")


if __name__ == "__main__":
    unittest.main()
