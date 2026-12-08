# -*- coding: utf-8 -*-
import unittest

from core.dice.roller import FakeRoller
from core.dice.rules import coc7


class DiceCoc7Test(unittest.TestCase):
    def test_success_level_house_rules(self):
        cases = [
            (40, 64, 0, "失败"),
            (40, 15, 0, "困难成功"),
            (40, 8, 0, "极难成功"),
            (40, 1, 0, "大成功"),
            (40, 96, 0, "大失败"),
            (60, 96, 0, "失败"),
            (60, 100, 0, "大失败"),
            (50, 3, 2, "大成功"),
            (50, 97, 2, "大失败"),
            (50, 3, 3, "大成功"),
            (50, 97, 3, "大失败"),
            (40, 1, 1, "大成功"),
            (60, 5, 1, "大成功"),
            (60, 100, 1, "大失败"),
            (50, 5, 4, "大成功"),
            (40, 100, 4, "大失败"),
            (50, 2, 5, "大成功"),
            (40, 99, 5, "大失败"),
            (60, 99, 5, "大失败"),
        ]
        for target, roll, rule, expected in cases:
            with self.subTest(target=target, roll=roll, rule=rule):
                self.assertEqual(
                    coc7.success_level(target, roll, rule), expected)

    def test_roll_check_bonus_and_penalty(self):
        check = coc7.roll_check(
            FakeRoller([51, 10, 2]), 40, house_rule=0, bonus_count=2)
        self.assertEqual(check.roll, 1)
        self.assertEqual(check.level, "大成功")
        check = coc7.roll_check(
            FakeRoller([9, 9]), 40, house_rule=0, penalty_count=1)
        self.assertEqual(check.roll, 99)
        self.assertEqual(check.level, "大失败")

    def test_difficulty_requires_level(self):
        check = coc7.roll_check(
            FakeRoller([20]), 40, house_rule=0, difficulty="困难")
        self.assertEqual(check.level, "困难成功")
        check = coc7.roll_check(
            FakeRoller([30]), 40, house_rule=0, difficulty="困难")
        self.assertEqual(check.level, "失败")
        check = coc7.roll_check(
            FakeRoller([8]), 40, house_rule=0, difficulty="极难")
        self.assertEqual(check.level, "极难成功")

    def test_generate_investigator(self):
        roller = FakeRoller([3] * 27)
        result = coc7.generate_investigator(roller)
        attrs = result["attributes"]
        for name in ("力量", "敏捷", "体质", "体型", "外貌", "教育", "智力", "意志"):
            self.assertEqual(attrs[name], 45)
        self.assertEqual(attrs["幸运"], 45)
        self.assertEqual(attrs["生命"], 9)
        self.assertEqual(result["total"], 360)
        self.assertEqual(result["total_with_luck"], 405)

    def test_house_rule_descriptions(self):
        rules = coc7.house_rule_descriptions()
        for number in range(6):
            self.assertIn(str(number), rules)


if __name__ == "__main__":
    unittest.main()
