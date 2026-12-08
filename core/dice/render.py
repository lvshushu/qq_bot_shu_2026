# -*- coding: utf-8 -*-
"""统一输出渲染。"""
from __future__ import annotations

from core.dice.cards import sorted_attributes


def render_roll(name: str, expression: str, roll, reason: str = "") -> str:
    expr = (expression or "D100").strip()
    prefix = f"由于{reason}，" if reason else ""
    if roll.display and roll.display != str(roll.value):
        return f"{prefix}{name}掷出了 {expr}={roll.value}（{roll.display}）"
    return f"{prefix}{name}掷出了 {expr}={roll.value}"


def render_check(name: str, label: str, check, difficulty: str | None = None) -> str:
    if check.bonus_count or check.penalty_count:
        mode = "b" if check.bonus_count else "p"
        count = check.bonus_count or check.penalty_count
        kind = "奖励" if mode == "b" else "惩罚"
        label_text = f"{mode}{count if count != 1 else ''}"
        detail = (
            f"{label_text}={check.roll}/{check.target}, "
            f"([D100={check.raw_roll}, {kind} "
            f"{' '.join(str(x) for x in check.tens_dice)}]) {check.level}"
        )
    else:
        detail = f"D100={check.roll}/{check.target} {check.level}"
    return f"{name}的\"{label}\"检定结果为: {detail}"


def render_san(name: str, check, old_san: int, new_san: int,
               loss: int, actual_loss: int, difficulty: str | None = None) -> str:
    if check.bonus_count or check.penalty_count:
        mode = "b" if check.bonus_count else "p"
        count = check.bonus_count or check.penalty_count
        head = (
            f"{mode}{count if count != 1 else ''}={check.roll}/{check.target}, "
            f"([D100={check.raw_roll}, "
            f"{'奖励' if mode == 'b' else '惩罚'} "
            f"{' '.join(str(x) for x in check.tens_dice)}]) {check.level}"
        )
    else:
        head = f"d100={check.roll}/{check.target} {check.level}"
    if actual_loss <= 0:
        change = "无理智损失"
    else:
        change = f"扣除{loss}={actual_loss}点"
    return (
        f"{name}的理智检定:\n{head}\n"
        f"理智变化: {old_san} -> {new_san} ({change})"
    )


def render_card(card: dict, header: bool = True) -> str:
    lines = []
    if header:
        lines.append(f"角色卡「{card.get('name') or '未命名'}」:")
    attrs = card.get("attributes") or {}
    if attrs:
        for name, value in sorted_attributes(attrs):
            lines.append(f"{name}: {value}")
    else:
        lines.append("（空角色卡）")
    lines.append(f"状态: {card.get('status', 'active')}")
    return "\n".join(lines)


def render_card_line(index: int, card: dict, active_id: str | None) -> str:
    status = "active" if card.get("card_id") == active_id else "dead"
    if card.get("status") == "dead":
        status = "dead"
    return (f"{index}. [{status}] {card.get('name') or '未命名'} "
            f"({card.get('card_id')})")


def render_coc(name: str, result: dict, count: int = 1) -> str:
    attrs = result["attributes"]
    lines = [f"{name}的七版 CoC 人物作成:"]
    lines.append(
        f"力量:{attrs['力量']} 敏捷:{attrs['敏捷']} 意志:{attrs['意志']}")
    lines.append(
        f"体质:{attrs['体质']} 外貌:{attrs['外貌']} 教育:{attrs['教育']}")
    lines.append(f"体型:{attrs['体型']} 智力:{attrs['智力']}")
    lines.append(
        f"HP:{attrs['生命']} 幸运:{attrs['幸运']} "
        f"[{result['total']}/{result['total_with_luck']}]")
    return "\n".join(lines)


def render_group_status(group_id: int, state: dict, whitelist: bool) -> str:
    enabled = "开启" if state.get("enabled") else "关闭"
    white = "已启用" if whitelist else "关闭"
    return (
        f"骰娘状态: 白名单={white} | 运行时={enabled} | "
        f"规则={state.get('rule', 'coc7')} | 房规={state.get('house_rule', 0)} | "
        f"默认骰=D{state.get('default_die', 100)}"
    )
