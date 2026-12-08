# -*- coding: utf-8 -*-
"""V1 骰点表达式：词法、语法、求值。

只支持整数、XdY、四则运算、括号、CoC 奖励/惩罚骰。
禁止 eval/exec；所有输入有长度、骰数、面数、嵌套深度限制。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import List, Optional


MAX_EXPR_LEN = 200
MAX_DICE_COUNT = 100
MAX_DICE_SIDES = 1000
MAX_DEPTH = 50

_TOKEN_RE = re.compile(r"\s*(?:(\d+)|([dDbBpP])|([()+\-*/]))")
_UNKNOWN_RE = re.compile(r"\s*(\S)")


class DiceError(ValueError):
    """用户可见的骰点错误。"""


@dataclass
class RollValue:
    value: int
    display: str
    rolls: List[int] = field(default_factory=list)


class _Parser:
    def __init__(self, text: str, roller, default_die: int = 100,
                 allow_bonus: bool = True):
        self.text = text
        self.roller = roller
        self.default_die = default_die
        self.allow_bonus = allow_bonus
        self.tokens = self._tokenize(text)
        self.pos = 0
        self.depth = 0
        self.dice_count = 0

    def _tokenize(self, text: str):
        tokens = []
        pos = 0
        while pos < len(text):
            match = _TOKEN_RE.match(text, pos)
            if not match:
                if text[pos:].strip():
                    raise DiceError("表达式无法识别，请检查后重试。")
                break
            number, die, op = match.groups()
            if number is not None:
                tokens.append(("NUM", int(number)))
            elif die is not None:
                lower = die.lower()
                if lower == "d":
                    tokens.append(("DIE", lower))
                else:
                    tokens.append(("OP", lower))
            elif op is not None:
                tokens.append(("OP", op))
            pos = match.end()
        return tokens

    def peek(self):
        if self.pos >= len(self.tokens):
            return None
        return self.tokens[self.pos]

    def take(self):
        token = self.peek()
        if token is not None:
            self.pos += 1
        return token

    def expect_op(self, op: str):
        token = self.take()
        if token != ("OP", op):
            raise DiceError("表达式无法识别，请检查后重试。")

    def parse(self) -> RollValue:
        if not self.tokens:
            raise DiceError("表达式无法识别，请检查后重试。")
        value = self.parse_expr()
        if self.peek() is not None:
            raise DiceError("表达式无法识别，请检查后重试。")
        return value

    def parse_expr(self) -> RollValue:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise DiceError("表达式嵌套过深，请简化后重试。")
        left = self.parse_term()
        while True:
            token = self.peek()
            if token in (("OP", "+"), ("OP", "-")):
                self.take()
                right = self.parse_term()
                op = token[1]
                left = RollValue(
                    left.value + right.value if op == "+" else left.value - right.value,
                    f"{left.display}{op}{right.display}",
                    left.rolls + right.rolls,
                )
            else:
                break
        self.depth -= 1
        return left

    def parse_term(self) -> RollValue:
        left = self.parse_unary()
        while True:
            token = self.peek()
            if token in (("OP", "*"), ("OP", "/")):
                self.take()
                right = self.parse_unary()
                if token[1] == "*":
                    value = left.value * right.value
                else:
                    value = _int_div(left.value, right.value)
                left = RollValue(value, f"{left.display}{token[1]}{right.display}",
                                 left.rolls + right.rolls)
            else:
                break
        return left

    def parse_unary(self) -> RollValue:
        token = self.peek()
        if token == ("OP", "-"):
            self.take()
            child = self.parse_unary()
            return RollValue(-child.value, f"-{child.display}", child.rolls)
        if token == ("OP", "+"):
            self.take()
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self) -> RollValue:
        token = self.take()
        if token is None:
            raise DiceError("表达式无法识别，请检查后重试。")

        kind, value = token
        if kind == "NUM":
            next_token = self.peek()
            if next_token and next_token[0] == "DIE":
                self.take()
                sides_token = self.peek()
                if not sides_token or sides_token[0] != "NUM":
                    raise DiceError("表达式无法识别，请检查后重试。")
                self.take()
                return self._roll_dice(value, sides_token[1])
            return RollValue(value, str(value), [])

        if kind == "DIE":
            sides = self.default_die
            sides_token = self.peek()
            if sides_token and sides_token[0] == "NUM":
                self.take()
                sides = sides_token[1]
            return self._roll_dice(1, sides)

        if kind == "OP" and value in ("b", "p"):
            if not self.allow_bonus:
                raise DiceError("该表达式不支持奖励骰/惩罚骰。")
            count = 1
            count_token = self.peek()
            if count_token and count_token[0] == "NUM":
                self.take()
                count = count_token[1]
            return self._roll_percentile(value, count)

        if kind == "OP" and value == "(":
            inner = self.parse_expr()
            self.expect_op(")")
            return RollValue(inner.value, f"({inner.display})", inner.rolls)

        raise DiceError("表达式无法识别，请检查后重试。")

    def _check_sides(self, sides: int):
        if sides < 2 or sides > MAX_DICE_SIDES:
            raise DiceError(
                "数值超出限制：骰子数量最多 100 个，骰面 2-1000，表达式最长 200 字符。")

    def _roll_dice(self, count: int, sides: int) -> RollValue:
        if count < 1 or count > MAX_DICE_COUNT:
            raise DiceError(
                "数值超出限制：骰子数量最多 100 个，骰面 2-1000，表达式最长 200 字符。")
        self._check_sides(sides)
        self.dice_count += count
        if self.dice_count > MAX_DICE_COUNT:
            raise DiceError(
                "数值超出限制：骰子数量最多 100 个，骰面 2-1000，表达式最长 200 字符。")
        rolls = [self.roller.roll(sides) for _ in range(count)]
        total = sum(rolls)
        if count == 1:
            display = f"{count}d{sides}={total}[{rolls[0]}]"
        else:
            display = f"{count}d{sides}={total}[{','.join(str(x) for x in rolls)}]"
        return RollValue(total, display, rolls)

    def _roll_percentile(self, mode: str, count: int) -> RollValue:
        result, raw, tens_dice = roll_percentile(
            self.roller,
            bonus_count=count if mode == "b" else 0,
            penalty_count=count if mode == "p" else 0,
        )
        label = mode
        if count != 1:
            label += str(count)
        kind = "奖励" if mode == "b" else "惩罚"
        display = (
            f"{label}=[D100={raw}, {kind} {' '.join(str(x) for x in tens_dice)}]"
        )
        return RollValue(result, display, [raw] + tens_dice)


def roll_percentile(roller, bonus_count: int = 0, penalty_count: int = 0):
    """返回 (判定值, 原始D100, 十位骰列表)。"""
    if bonus_count < 0 or penalty_count < 0:
        raise DiceError("奖励骰/惩罚骰数量不能为负。")
    if bonus_count and penalty_count:
        raise DiceError("不能同时使用奖励骰和惩罚骰。")
    count = bonus_count or penalty_count
    if count > MAX_DICE_COUNT:
        raise DiceError(
            "数值超出限制：骰子数量最多 100 个，骰面 2-1000，表达式最长 200 字符。")
    raw = roller.roll(100)
    tens_dice = [roller.roll(10) % 10 for _ in range(count)]
    original_tens = (raw // 10) % 10
    chosen = (min if bonus_count else max)([original_tens] + tens_dice)
    result = chosen * 10 + (raw % 10)
    if result == 0:
        result = 100
    return result, raw, tens_dice


def _int_div(left: int, right: int) -> int:
    if right == 0:
        raise DiceError("表达式包含除零。")
    if left == 0:
        return 0
    sign = -1 if (left < 0) != (right < 0) else 1
    return sign * (abs(left) // abs(right))


def roll_expression(expression: str, roller, default_die: int = 100,
                    allow_bonus: bool = True) -> RollValue:
    text = (expression or "").strip()
    if not text:
        raise DiceError("表达式无法识别，请检查后重试。")
    if len(text) > MAX_EXPR_LEN:
        raise DiceError(
            "数值超出限制：骰子数量最多 100 个，骰面 2-1000，表达式最长 200 字符。")
    return _Parser(text, roller, default_die=default_die,
                   allow_bonus=allow_bonus).parse()


def split_expression_reason(text: str) -> tuple[str, str]:
    """把“表达式 + 原因”拆开；原因从第一个非表达式字符开始。"""
    raw = (text or "").strip()
    if not raw:
        return "", ""
    match = re.match(r"[0-9dDbBpP+\-*/().\s]+", raw)
    if not match:
        return raw, ""
    expression = match.group(0).strip()
    reason = raw[match.end():].strip()
    return expression, reason
