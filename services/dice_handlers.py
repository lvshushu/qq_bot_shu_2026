# -*- coding: utf-8 -*-
"""骰娘 V1 指令处理 mixin。"""
from __future__ import annotations

import copy
import re
from typing import Optional

from core.dice import cards as card_util
from core.dice import help as dice_help
from core.dice import render
from core.dice.commands import extract_at_target
from core.dice.expr import DiceError, roll_expression
from core.dice.rules import coc7
from services.dice_types import (
    DiceResult, DiceSilent, SUCCESS_LEVELS as _SUCCESS,
    DEAD_MSG as _DEAD_MSG, NO_ACTIVE_MSG as _NO_ACTIVE_MSG,
    RUNTIME_MSG as _RUNTIME_MSG,
)


class DiceCommandMixin:
    def _cmd_help(self, args):
        return DiceResult(dice_help.render_help(args))

    def _cmd_bot(self, scope, owner_id, args, user_id, is_admin, whitelist):
        text = (args or "").strip().lower()
        if scope == "private":
            if text in ("on", "off"):
                return DiceResult("私聊无需开关，骰娘在私聊始终可用。")
            return DiceResult("私聊骰娘始终可用。")
        state = self._group(owner_id)
        if not text:
            return DiceResult(render.render_group_status(owner_id, state, whitelist))
        if text == "on":
            if not whitelist:
                raise DiceSilent()
            state["enabled"] = True
            self._save_group(state)
            return DiceResult("骰娘已开启（CoC7，房规 %s，D%s）。" % (
                state.get("house_rule", 0), state.get("default_die", 100)))
        if text == "off":
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            state["enabled"] = False
            self._save_group(state)
            return DiceResult("骰娘已关闭。")
        raise DiceError("用法: .bot / .bot on / .bot off")

    def _cmd_roll(self, scope, owner_id, command, args, display_name):
        expression, reason = self._split_reason(args)
        if not expression:
            expression = "1d100"
        state = self._group(owner_id) if scope == "group" else {}
        default_die = int(state.get("default_die", 100))
        roll = roll_expression(expression, self.roller, default_die=default_die)
        text = render.render_roll(display_name, expression, roll, reason)
        if command == "rh":
            if scope == "private":
                return DiceResult(text, rolls=roll.rolls)
            return DiceResult(
                "命运正在低语！",
                private_text=text,
                private_target=None,
                private_fail_text="暗骰结果私聊发送失败，请先添加骰娘为好友。",
                rolls=roll.rolls,
            )
        return DiceResult(text, rolls=roll.rolls)

    def _split_reason(self, args):
        from core.dice.expr import split_expression_reason
        return split_expression_reason(args or "")

    def _split_modifiers(self, args):
        text = (args or "").strip()
        bonus_count = 0
        penalty_count = 0
        match = re.match(r"^(?:(b|p)\s*(\d*)\s+)?(.*)$", text, re.I)
        if match and match.group(1):
            count = int(match.group(2) or 1)
            if count < 1:
                raise DiceError("奖励骰/惩罚骰数量必须大于 0。")
            if match.group(1).lower() == "b":
                bonus_count = count
            else:
                penalty_count = count
            text = match.group(3).strip()
        difficulty = None
        for name in ("极难", "困难"):
            if text.startswith(name):
                difficulty = name
                text = text[len(name):].strip()
                break
        if not text:
            raise DiceError("缺少技能名。")
        return bonus_count, penalty_count, difficulty, text

    def _resolve_skill(self, skill_text: str, card: Optional[dict]):
        text = (skill_text or "").strip()
        if not text:
            raise DiceError("缺少技能名。")
        fixed = re.match(r"^(.+?)(\d+)$", text)
        if fixed and not re.search(r"[+\-]\d+$", text):
            name = fixed.group(1).strip()
            return card_util.normalize_attribute(name), int(fixed.group(2)), True
        delta_match = re.match(r"^(.+?)([+\-])(\d+)$", text)
        if delta_match:
            name = card_util.normalize_attribute(delta_match.group(1))
            if not card:
                raise DiceError(_NO_ACTIVE_MSG)
            attrs = card.get("attributes") or {}
            if name not in attrs:
                raise DiceError("未找到技能「%s」，请先使用 .st 录入。" % name)
            delta = int(delta_match.group(3))
            if delta_match.group(2) == "-":
                delta = -delta
            return name, int(attrs[name]) + delta, False
        name = card_util.normalize_attribute(text)
        if not card:
            raise DiceError(_NO_ACTIVE_MSG)
        attrs = card.get("attributes") or {}
        if name not in attrs:
            raise DiceError("未找到技能「%s」，请先使用 .st 录入。" % name)
        return name, int(attrs[name]), False

    def _cmd_check(self, scope, owner_id, command, args, user_id,
                   display_name, is_admin):
        if command in ("rav", "rcv"):
            return self._cmd_rav(scope, owner_id, command, args, user_id,
                                 display_name)
        hidden = command in ("rah", "rch")
        house_rule = 0 if command in ("rc", "rch") else int(
            (self._group(owner_id) if scope == "group" else {}).get(
                "house_rule", 0))
        bonus_count, penalty_count, difficulty, skill_text = self._split_modifiers(args)
        if "@" in skill_text or "[CQ:at" in skill_text:
            raise DiceError("对抗检定请使用 .rav。")
        card = None
        fixed = re.match(r"^.+?\d+$", skill_text) and not re.search(
            r"[+\-]\d+$", skill_text)
        if not fixed:
            card = self._active_or_error(scope, owner_id, user_id)
        label, base_target, _fixed = self._resolve_skill(skill_text, card)
        base_target = max(0, int(base_target))
        check = coc7.roll_check(
            self.roller, base_target, house_rule=house_rule,
            bonus_count=bonus_count, penalty_count=penalty_count,
            difficulty=difficulty)
        display_target = base_target
        if difficulty == "困难":
            display_target = base_target // 2
        elif difficulty == "极难":
            display_target = base_target // 5
        check.target = display_target
        label_text = (difficulty or "") + skill_text
        text = render.render_check(display_name, label_text, check, difficulty)
        if hidden:
            if scope == "private":
                return DiceResult(text, rolls=[check.raw_roll])
            return DiceResult(
                "已进行暗中检定。",
                private_text=text,
                private_target=None,
                private_fail_text="暗中检定私聊发送失败，请先添加骰娘为好友。",
                rolls=[check.raw_roll],
            )
        return DiceResult(text, rolls=[check.raw_roll])

    def _split_difficulty(self, text):
        value = (text or "").strip()
        for name in ("极难", "困难"):
            if value.startswith(name):
                return name, value[len(name):].strip()
        return None, value

    def _cmd_rav(self, scope, owner_id, command, args, user_id, display_name):
        text, target_id = extract_at_target(args)
        if target_id is None:
            raise DiceError("对抗检定需要 @对手。")
        parts = text.split()
        if len(parts) == 1:
            own_text = opp_text = parts[0]
        elif len(parts) >= 2:
            own_text, opp_text = parts[0], parts[1]
        else:
            raise DiceError("缺少技能名。")
        house_rule = 0 if command == "rcv" else int(
            (self._group(owner_id) if scope == "group" else {}).get(
                "house_rule", 0))
        own_diff, own_skill = self._split_difficulty(own_text)
        opp_diff, opp_skill = self._split_difficulty(opp_text)
        own_card = self._active_or_error(scope, owner_id, user_id)
        opp_card = self._active_or_error(scope, owner_id, target_id)
        own_label, own_target, _ = self._resolve_skill(own_skill, own_card)
        opp_label, opp_target, _ = self._resolve_skill(opp_skill, opp_card)
        own_check = coc7.roll_check(
            self.roller, own_target, house_rule, difficulty=own_diff)
        opp_check = coc7.roll_check(
            self.roller, opp_target, house_rule, difficulty=opp_diff)
        own_name = display_name
        opp_name = opp_card.get("name") or str(target_id)
        lines = [
            "对抗检定:",
            f"{own_name} {own_text} -> 属性值:{own_target} 判定值:{own_check.roll} {own_check.level}",
            f"{opp_name} {opp_text} -> 属性值:{opp_target} 判定值:{opp_check.roll} {opp_check.level}",
        ]
        result = coc7.compare_levels(own_check.level, opp_check.level)
        if result > 0:
            lines.append(f"{own_name} 胜出！")
        elif result < 0:
            lines.append(f"{opp_name} 胜出！")
        else:
            lines.append("平手！请根据场景自行判断。")
        return DiceResult("\n".join(lines),
                          rolls=[own_check.raw_roll, opp_check.raw_roll])

    def _roll_loss(self, expression: str) -> int:
        text = (expression or "0").strip()
        if not text:
            return 0
        value = roll_expression(text, self.roller, allow_bonus=False)
        return max(0, int(value.value))

    def _cmd_sc(self, scope, owner_id, user_id, args, display_name):
        raw = (args or "").strip()
        if not raw:
            raise DiceError("用法: .sc <成功损失>/<失败损失>")
        if raw.lower().startswith(("b ", "p ")):
            raise DiceError("V1 的 .sc 不支持奖励骰/惩罚骰。")
        if "/" in raw:
            left, right = raw.split("/", 1)
            success_expr, fail_expr = left.strip(), right.strip()
        else:
            success_expr, fail_expr = "0", raw
        card = self._active_or_error(scope, owner_id, user_id)
        attrs = card.get("attributes") or {}
        san_name = "理智"
        if san_name not in attrs:
            raise DiceError("角色卡未录入 SAN/理智值，请先使用 .st 设置。")
        old_san = max(0, int(attrs.get(san_name) or 0))
        if old_san <= 0:
            return DiceResult("理智已归零，无需检定。")
        house_rule = int(
            (self._group(owner_id) if scope == "group" else {}).get(
                "house_rule", 0))
        check = coc7.roll_check(self.roller, old_san, house_rule=house_rule)
        success = check.level in _SUCCESS
        loss_expr = success_expr if success else fail_expr
        loss = self._roll_loss(loss_expr)
        actual = min(loss, old_san)
        new_san = max(0, old_san - loss)
        attrs[san_name] = new_san
        card["attributes"] = attrs
        self._save_card(card)
        text = render.render_san(
            display_name, check, old_san, new_san, loss, actual)
        if new_san <= 0:
            text += "\n理智已归零。"
        return DiceResult(text, rolls=[check.raw_roll, loss])

    def _cmd_st(self, scope, owner_id, user_id, args, display_name):
        raw = (args or "").strip()
        if not raw or raw.lower() == "help":
            return DiceResult(dice_help.HELP["st"])
        parts = raw.split()
        sub = parts[0].lower()
        if sub == "show":
            card = self._active_or_error(scope, owner_id, user_id)
            attr = " ".join(parts[1:]).strip()
            return DiceResult(render.render_card(card, header=False)
                              if not attr else card_util.format_attributes(
                                  card.get("attributes") or {}, attr))
        if sub == "clr":
            card = self._active_or_error(scope, owner_id, user_id)
            card["attributes"] = {}
            self._save_card(card)
            return DiceResult("角色卡属性已清空。")
        if sub == "del":
            names = parts[1:]
            if not names:
                raise DiceError("请指定要删除的属性。")
            card = self._active_or_error(scope, owner_id, user_id)
            attrs = card.get("attributes") or {}
            removed = []
            for name in names:
                key = card_util.normalize_attribute(name)
                if key in attrs:
                    attrs.pop(key, None)
                    removed.append(key)
            card["attributes"] = attrs
            self._save_card(card)
            return DiceResult("已删除: %s" % ("、".join(removed) or "无"))
        card = self._st_card(scope, owner_id, user_id, display_name)
        attrs = card.get("attributes") or {}
        tokens = raw.split()
        changes = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            attr = None
            expr = None
            match = re.match(r"^([^\d+\-]+)([+\-].+)$", token)
            if match and match.group(2) not in ("+", "-"):
                attr, expr = match.group(1), match.group(2)
            else:
                match = re.match(r"^([^\d]+?)(\d.*)$", token)
                if match:
                    attr, expr = match.group(1), match.group(2)
                elif index + 1 < len(tokens):
                    attr, expr = token, tokens[index + 1]
                    index += 1
            if not attr or not expr:
                raise DiceError("无法识别属性录入: %s" % token)
            key = card_util.validate_attribute_name(
                card_util.normalize_attribute(attr))
            value = roll_expression(expr, self.roller, allow_bonus=False)
            delta = expr.strip().startswith(("+", "-"))
            old = int(attrs.get(key, 0))
            new = old + value.value if delta else value.value
            if key in ("生命", "理智", "魔法"):
                new = max(0, new)
            attrs[key] = new
            changes.append(f"{key}({old} -> {new})")
            index += 1
        if len(attrs) > int(self._limits().get("max_attributes") or 200):
            raise DiceError("角色卡属性数量已达上限。")
        card["attributes"] = attrs
        self._save_card(card)
        return DiceResult("已录入 %s 条数据: %s" % (
            len(changes), "，".join(changes)))

    def _cmd_nn(self, scope, owner_id, user_id, args, display_name):
        card = self._active_or_error(scope, owner_id, user_id)
        raw = (args or "").strip()
        if not raw:
            return DiceResult("当前角色名: %s" % (card.get("name") or ""))
        if raw.lower() == "clr":
            card["name"] = display_name or ""
        else:
            card["name"] = card_util.validate_role_name(
                raw, int(self._limits().get("max_name_len") or 32))
        self._save_card(card)
        return DiceResult("角色名已设置为: %s" % card["name"])

    def _cmd_pc(self, scope, owner_id, user_id, args):
        parts = (args or "").strip().split(None, 1)
        sub = parts[0].lower() if parts else "list"
        rest = parts[1].strip() if len(parts) > 1 else ""
        if sub == "list":
            return self._pc_list(scope, owner_id, user_id)
        if sub == "show":
            return self._pc_show(scope, owner_id, user_id, rest)
        if sub == "new":
            name = card_util.validate_role_name(
                rest, int(self._limits().get("max_name_len") or 32))
            card = self._create_card(scope, owner_id, user_id, name)
            return DiceResult("已创建角色卡「%s」。" % card["name"])
        if sub == "tear":
            card = self._select_card(scope, owner_id, user_id, rest or None)
            self._tear_card(card)
            return DiceResult("角色卡「%s」已撕毁，数据保留。可使用 .pc show 查看，或 .pc new 新建。" % (
                card.get("name") or "未命名"))
        if sub == "move":
            return self._pc_move(scope, owner_id, user_id, rest)
        raise DiceError("用法: .pc list/show/new/tear/move")

    def _pc_list(self, scope, owner_id, user_id):
        if scope == "group":
            lines = self._list_cards(scope, owner_id, user_id)
            body = "本群角色卡:\n" + ("\n".join(lines) if lines else "（无）")
            return DiceResult(self._limit(body))
        lines = ["私聊角色卡:"]
        private_lines = self._list_cards(scope, owner_id, user_id)
        lines.extend(private_lines or ["（无）"])
        for group_id in self._group_ids_for_user(user_id):
            group_lines = self._list_cards("group", group_id, user_id)
            if group_lines:
                lines.append("群 %s:" % group_id)
                lines.extend(group_lines)
        return DiceResult(self._limit("\n".join(lines)))

    def _pc_show(self, scope, owner_id, user_id, rest):
        group_id = None
        selector = rest or None
        if scope == "private" and rest:
            parts = rest.split(None, 1)
            if parts[0].isdigit():
                group_id = int(parts[0])
                selector = parts[1].strip() if len(parts) > 1 else None
                owner_id = group_id
            else:
                owner_id = user_id
        card = self._select_card(scope if group_id is None else "group",
                                 owner_id, user_id, selector)
        return DiceResult(render.render_card(card))

    def _pc_move(self, scope, owner_id, user_id, rest):
        if scope != "group":
            raise DiceError(".pc move 只能在群聊使用。")
        target_text = (rest or "").strip()
        if not target_text.isdigit():
            raise DiceError("用法: .pc move <目标群号>")
        target = int(target_text)
        if target == int(owner_id):
            raise DiceError("目标群不能等于当前群。")
        source = int(owner_id)
        with self.storage.locks(
                ["global", "group:%s" % source, "group:%s" % target]):
            source_index = self._index("group", source, user_id)
            card_id = source_index.get("active_card_id")
            if not card_id:
                raise DiceError(_NO_ACTIVE_MSG)
            card = self.storage.load_card("group", source, user_id, card_id)
            if card.get("status") != "active":
                raise DiceError(_DEAD_MSG)
            target_index = self._index("group", target, user_id)
            if target_index.get("active_card_id"):
                raise DiceError("目标群已有活跃角色卡，无法迁移。")
            if len(target_index.get("cards") or []) >= self._max_cards():
                raise DiceError("目标群角色卡数量已达上限。")
            moved = copy.deepcopy(card)
            moved["owner_id"] = target
            moved["updated_at"] = card_util.now_iso()
            self.storage.save_card(moved)
            target_index.setdefault("cards", []).insert(
                0, card_util.card_summary(moved))
            target_index["active_card_id"] = moved["card_id"]
            self._save_index("group", target, user_id, target_index)
            source_index["active_card_id"] = None
            source_index["cards"] = [
                item for item in source_index.get("cards") or []
                if item.get("card_id") != moved["card_id"]]
            self._save_index("group", source, user_id, source_index)
            self.storage.delete_card("group", source, user_id, moved["card_id"])
        return DiceResult("角色卡已迁移到群 %s；源群不再可见。" % target)

    def _cmd_coc(self, args, display_name):
        text = (args or "").strip()
        if text and not text.isdigit():
            raise DiceError("用法: .coc [数量]")
        count = int(text) if text else 1
        maximum = int(self._limits().get("max_coc_count") or 5)
        if count < 1 or count > maximum:
            raise DiceError("生成数量必须在 1-%s 之间。" % maximum)
        blocks = []
        for _ in range(count):
            result = coc7.generate_investigator(self.roller)
            blocks.append(render.render_coc(display_name, result))
        return DiceResult("\n\n".join(blocks))

    def _cmd_setcoc(self, scope, owner_id, args, user_id, is_admin, group_id):
        raw = (args or "").strip().lower()
        if scope != "group":
            raise DiceError("房规只能在群聊设置。")
        state = self._group(owner_id)
        rules = coc7.house_rule_descriptions()
        if not raw:
            current = state.get("house_rule", 0)
            return DiceResult("当前房规: %s - %s" % (
                current, rules.get(str(current), "")))
        if raw == "details":
            return DiceResult("\n".join(
                "%s: %s" % (key, value) for key, value in rules.items()))
        if raw == "dg":
            raise DiceError("该功能 V1 暂未开放。")
        if raw.isdigit() and raw in rules:
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            state["house_rule"] = int(raw)
            self._save_group(state)
            return DiceResult("房规已设置为 %s。" % raw)
        raise DiceError("房规只能是 0-5。")

    def _cmd_set(self, scope, owner_id, args, user_id, is_admin, group_id):
        if scope != "group":
            raise DiceError("规则设置只能在群聊使用。")
        raw = (args or "").strip().lower()
        state = self._group(owner_id)
        if not raw or raw == "info":
            return DiceResult(
                "规则=%s | 默认骰=D%s | 房规=%s" % (
                    state.get("rule", "coc7"),
                    state.get("default_die", 100),
                    state.get("house_rule", 0)))
        if raw == "dnd":
            raise DiceError("该功能 V1 暂未开放。")
        if raw == "coc":
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            state["rule"] = "coc7"
            state["default_die"] = 100
            self._save_group(state)
            return DiceResult("已切换为 CoC7，默认 D100。")
        if raw == "clr":
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            state["default_die"] = 100
            self._save_group(state)
            return DiceResult("默认骰已恢复为 D100。")
        if raw.isdigit():
            die = int(raw)
            if die < 2 or die > 1000:
                raise DiceError("骰面必须在 2-1000 之间。")
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            state["default_die"] = die
            self._save_group(state)
            return DiceResult("默认骰已设置为 D%s。" % die)
        raise DiceError("用法: .set info / .set coc / .set <面数> / .set clr")

    def _cmd_log(self, scope, owner_id, args, user_id, is_admin, group_id):
        if scope != "group":
            raise DiceError("日志仅在群聊可用。")
        parts = (args or "").strip().split(None, 1)
        sub = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        if sub == "new":
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            return DiceResult(self._log_new(owner_id, rest, user_id))
        if sub == "on":
            return DiceResult(self._log_on(owner_id))
        if sub == "off":
            return DiceResult(self._log_off(owner_id))
        if sub == "end":
            if not self._can_manage(user_id, is_admin):
                raise DiceError("需要群管理员或骰主权限。")
            return DiceResult(self._log_end(owner_id))
        raise DiceError("用法: .log new <名> / .log on / .log off / .log end")
