# -*- coding: utf-8 -*-
import unittest

from core.dice.commands import parse_command, split_expression_reason
from core.dice.expr import DiceError, roll_expression
from core.dice.roller import FakeRoller


class DiceExprTest(unittest.TestCase):
    def test_basic_expressions(self):
        cases = [
            ("3d6+2", [1, 2, 3], 8),
            ("2d6*3", [2, 5], 21),
            ("(1d6+2)*2", [3], 10),
            ("1d6/2", [5], 2),
            ("-1d6+10", [4], 6),
            ("2d6 + 3", [2, 4], 9),
        ]
        for expression, values, expected in cases:
            with self.subTest(expression=expression):
                result = roll_expression(expression, FakeRoller(values))
                self.assertEqual(result.value, expected)

    def test_default_die(self):
        result = roll_expression("d", FakeRoller([7]), default_die=20)
        self.assertEqual(result.value, 7)

    def test_bonus_and_penalty(self):
        self.assertEqual(
            roll_expression("b", FakeRoller([72, 4])).value, 42)
        self.assertEqual(
            roll_expression("b3", FakeRoller([96, 4, 6, 3])).value, 36)
        self.assertEqual(
            roll_expression("p4", FakeRoller([27, 5, 6, 8, 7])).value, 87)

    def test_limits_and_errors(self):
        for expression, values in [
            ("1/0", []),
            ("3d", []),
            ("0d6", []),
            ("1d1", []),
            ("101d6", []),
            ("1d1001", []),
            ("1d6 +", [1]),
            ("4d6k3", []),
        ]:
            with self.subTest(expression=expression):
                with self.assertRaises(DiceError):
                    roll_expression(expression, FakeRoller(values))

    def test_expression_reason_split(self):
        self.assertEqual(split_expression_reason("d50 天气不错"),
                         ("d50", "天气不错"))
        self.assertEqual(split_expression_reason("100 + 3 * 2"),
                         ("100 + 3 * 2", ""))
        self.assertEqual(split_expression_reason(""), ("", ""))

    def test_parse_command_aliases(self):
        self.assertEqual(parse_command(".r 1d6").command, "r")
        self.assertEqual(parse_command(".rd100").command, "r")
        self.assertEqual(parse_command(".r3d6").args, "3d6")
        self.assertEqual(parse_command(".roll 1d6").command, "r")
        self.assertEqual(parse_command("。r 1d6").command, "r")
        self.assertEqual(parse_command(".rb 侦查").args, "b 侦查")
        self.assertEqual(parse_command(".rb 2 侦查").args, "b 2 侦查")
        self.assertEqual(parse_command(".rb2 侦查").args, "b2 侦查")
        self.assertEqual(parse_command(".rap 侦查").args, "p 侦查")
        self.assertEqual(parse_command(".rch 侦查").command, "rch")
        self.assertEqual(parse_command(".rcv 侦查 @2").command, "rcv")
        self.assertIsNone(parse_command("画.帮助"))
        self.assertIsNone(parse_command("今日运势"))
        self.assertIsNone(parse_command("r 1d6"))

    def test_parse_command_at_prefix(self):
        parsed = parse_command("[CQ:at,qq=999] .r 1d6", bot_qq=999)
        self.assertEqual(parsed.command, "r")
        self.assertEqual(parsed.args, "1d6")
        self.assertIsNone(parse_command("[CQ:at,qq=998] .r 1d6", bot_qq=999))


if __name__ == "__main__":
    unittest.main()
