# -*- coding: utf-8 -*-
"""CoC 7 版判定规则。"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Optional

from core.dice.expr import DiceError, roll_percentile


_LEVEL_RANK = {
    "大失败": 0,
    "失败": 1,
    "成功": 2,
    "困难成功": 3,
    "极难成功": 4,
    "大成功": 5,
}

_DIFFICULTY_RANK = {"困难": 3, "极难": 4}


@dataclass
class CheckResult:
    raw_roll: int
    roll: int
    target: int
    level: str
    bonus_count: int = 0
    penalty_count: int = 0
    tens_dice: list = field(default_factory=list)


def house_rule_descriptions() -> dict:
    path = Path(__file__).resolve().parents[1] / "data" / "coc_house_rules.json"
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def success_level(target: int, roll: int, house_rule: int = 0) -> str:
    target = max(0, int(target))
    roll = int(roll)
    if house_rule not in (0, 1, 2, 3, 4, 5):
        raise DiceError("非法房规编号。")

    if house_rule == 0:
        crit_success = roll == 1
        crit_fail = (target < 50 and 96 <= roll <= 100) or (
            target >= 50 and roll == 100)
    elif house_rule == 1:
        crit_success = (target < 50 and roll == 1) or (
            target >= 50 and 1 <= roll <= 5)
        crit_fail = (target < 50 and 96 <= roll <= 100) or (
            target >= 50 and roll == 100)
    elif house_rule == 2:
        crit_success = 1 <= roll <= 5 and roll <= target
        crit_fail = 96 <= roll <= 100 and roll > target
    elif house_rule == 3:
        crit_success = 1 <= roll <= 5
        crit_fail = 96 <= roll <= 100
    elif house_rule == 4:
        crit_success = 1 <= roll <= 5 and roll <= target // 10
        crit_fail = (target < 50 and roll >= 96 + target // 10) or (
            target >= 50 and roll == 100)
    else:
        crit_success = 1 <= roll <= 2 and roll <= target // 5
        crit_fail = (target < 50 and 96 <= roll <= 100) or (
            target >= 50 and 99 <= roll <= 100)

    if crit_success:
        return "大成功"
    if crit_fail:
        return "大失败"
    if roll <= target // 5:
        return "极难成功"
    if roll <= target // 2:
        return "困难成功"
    if roll <= target:
        return "成功"
    return "失败"


def roll_check(roller, target: int, house_rule: int = 0,
               bonus_count: int = 0, penalty_count: int = 0,
               difficulty: Optional[str] = None) -> CheckResult:
    if bonus_count and penalty_count:
        raise DiceError("不能同时使用奖励骰和惩罚骰。")
    adjusted, raw, tens = roll_percentile(
        roller, bonus_count=bonus_count, penalty_count=penalty_count)
    level = success_level(target, adjusted, house_rule)
    if difficulty in _DIFFICULTY_RANK:
        if _LEVEL_RANK[level] < _DIFFICULTY_RANK[difficulty]:
            level = "失败"
    return CheckResult(
        raw_roll=raw,
        roll=adjusted,
        target=max(0, int(target)),
        level=level,
        bonus_count=bonus_count,
        penalty_count=penalty_count,
        tens_dice=tens,
    )


def compare_levels(left: str, right: str) -> int:
    """1 表示 left 胜，-1 表示 right 胜，0 平手。"""
    left_rank = _LEVEL_RANK.get(left, 1)
    right_rank = _LEVEL_RANK.get(right, 1)
    if left_rank > right_rank:
        return 1
    if left_rank < right_rank:
        return -1
    return 0


def generate_investigator(roller) -> dict:
    attrs = {}
    for name in ("力量", "敏捷", "体质", "体型", "外貌", "教育", "智力", "意志"):
        attrs[name] = sum(roller.roll(6) for _ in range(3)) * 5
    attrs["幸运"] = sum(roller.roll(6) for _ in range(3)) * 5
    attrs["生命"] = (attrs["体质"] + attrs["体型"]) // 10
    total = sum(attrs[name] for name in (
        "力量", "敏捷", "体质", "体型", "外貌", "教育", "智力", "意志"))
    return {
        "attributes": attrs,
        "total": total,
        "total_with_luck": total + attrs["幸运"],
    }
