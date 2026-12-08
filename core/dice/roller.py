# -*- coding: utf-8 -*-
"""骰娘随机源。生产环境用 secrets，测试注入 FakeRoller。"""
from __future__ import annotations

import secrets


class RandomRoller:
    def roll(self, sides: int) -> int:
        if sides < 1:
            raise ValueError("sides must be >= 1")
        return secrets.randbelow(sides) + 1


class FakeRoller:
    """按队列返回固定骰点；队列耗尽或越界直接报错，避免静默回退。"""

    def __init__(self, values):
        self._values = list(values)
        self.calls = []

    def roll(self, sides: int) -> int:
        if not self._values:
            raise AssertionError("FakeRoller exhausted")
        value = self._values.pop(0)
        if not isinstance(value, int) or value < 1 or value > sides:
            raise AssertionError(
                "FakeRoller value %r out of range 1..%s" % (value, sides))
        self.calls.append((sides, value))
        return value
