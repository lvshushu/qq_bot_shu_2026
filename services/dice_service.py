# -*- coding: utf-8 -*-
"""骰娘 V1 业务服务：CoC7 最小跑团 + 分群角色卡 + 基础日志。"""
from __future__ import annotations

from typing import Optional

from core.dice import cards as card_util
from core.dice import help as dice_help
from core.dice import render
from core.dice.commands import ParsedCommand
from core.dice.expr import DiceError
from core.dice.roller import RandomRoller
from services.dice_handlers import DiceCommandMixin
from services.dice_storage import DiceStorage
from services.dice_types import (
    DiceResult, DiceSilent, DEAD_MSG as _DEAD_MSG,
    NO_ACTIVE_MSG as _NO_ACTIVE_MSG, RUNTIME_MSG as _RUNTIME_MSG,
)


class DiceService(DiceCommandMixin):
    def __init__(self, data_dir: str = "data/dice", logger=None,
                 roller=None):
        self.storage = DiceStorage(data_dir=data_dir, logger=logger)
        self.logger = logger
        self.roller = roller or RandomRoller()

    def _limits(self):
        return self.storage.settings().get("limits") or {}

    def _max_cards(self) -> int:
        return int(self._limits().get("max_cards_per_scope") or 20)

    def _max_output(self) -> int:
        return int(self._limits().get("max_output_chars") or 4000)

    def _limit(self, text: str) -> str:
        limit = self._max_output()
        if len(text) <= limit:
            return text
        return text[:max(0, limit - 16)] + "\n...[已截断]"

    def _is_master(self, user_id: int) -> bool:
        return self.storage.master_qq() == int(user_id)

    def _can_manage(self, user_id: int, is_admin: bool) -> bool:
        return bool(is_admin) or self._is_master(user_id)

    def is_enabled(self, group_id: int) -> bool:
        return bool(self.storage.group_state(group_id).get("enabled"))

    def group_status(self, group_id: int, whitelist: bool) -> str:
        return render.render_group_status(
            group_id, self.storage.group_state(group_id), whitelist)

    def _group(self, group_id: int) -> dict:
        return self.storage.group_state(group_id)

    def _save_group(self, state: dict):
        self.storage.save_group_state(state)

    def _owner_id(self, scope: str, group_id: Optional[int], user_id: int) -> int:
        return int(group_id) if scope == "group" else int(user_id)

    def _scope_key(self, scope: str, owner_id: int) -> str:
        return ("group:%s" if scope == "group" else "private:%s") % int(owner_id)

    # ---------- 角色卡 ----------

    def _index(self, scope: str, owner_id: int, user_id: int) -> dict:
        return self.storage.index(scope, owner_id, user_id)

    def _save_index(self, scope: str, owner_id: int, user_id: int, index: dict):
        self.storage.save_index(scope, owner_id, user_id, index)

    def _active_card(self, scope: str, owner_id: int, user_id: int):
        index = self._index(scope, owner_id, user_id)
        card_id = index.get("active_card_id")
        if not card_id:
            return None
        return self.storage.load_card(scope, owner_id, user_id, card_id)

    def _has_dead(self, scope: str, owner_id: int, user_id: int) -> bool:
        index = self._index(scope, owner_id, user_id)
        return any(c.get("status") == "dead" for c in index.get("cards") or [])

    def _active_or_error(self, scope: str, owner_id: int, user_id: int) -> dict:
        card = self._active_card(scope, owner_id, user_id)
        if card and card.get("status") == "active":
            return card
        if self._has_dead(scope, owner_id, user_id):
            raise DiceError(_DEAD_MSG)
        raise DiceError(_NO_ACTIVE_MSG)

    def _st_card(self, scope: str, owner_id: int, user_id: int,
                 display_name: str) -> dict:
        card = self._active_card(scope, owner_id, user_id)
        if card and card.get("status") == "active":
            return card
        if self._has_dead(scope, owner_id, user_id):
            raise DiceError(_DEAD_MSG)
        return self._create_card(scope, owner_id, user_id, display_name or "调查员")

    def _select_card(self, scope: str, owner_id: int, user_id: int,
                     selector: Optional[str]) -> dict:
        index = self._index(scope, owner_id, user_id)
        summaries = index.get("cards") or []
        if not selector:
            active_id = index.get("active_card_id")
            if not active_id:
                raise DiceError(_NO_ACTIVE_MSG)
            return self.storage.load_card(scope, owner_id, user_id, active_id)
        raw = selector.strip()
        if raw.isdigit():
            number = int(raw)
            if number < 1 or number > len(summaries):
                raise DiceError("角色卡序号不存在。")
            return self.storage.load_card(
                scope, owner_id, user_id, summaries[number - 1]["card_id"])
        matches = [item for item in summaries
                   if item.get("card_id") == raw or item.get("name") == raw]
        if not matches:
            raise DiceError("未找到角色卡「%s」。" % raw)
        if len(matches) > 1:
            raise DiceError("存在多张同名角色卡，请使用序号或 card_id。")
        return self.storage.load_card(
            scope, owner_id, user_id, matches[0]["card_id"])

    def _create_card(self, scope: str, owner_id: int, user_id: int,
                     name: str) -> dict:
        index = self._index(scope, owner_id, user_id)
        if index.get("active_card_id"):
            raise DiceError("当前已有活跃角色卡，请先 .pc tear 或 .pc move。")
        if len(index.get("cards") or []) >= self._max_cards():
            raise DiceError("角色卡数量已达上限。")
        card = card_util.new_card(
            card_util.new_card_id(), scope, owner_id, user_id, name, {})
        self.storage.save_card(card)
        index.setdefault("cards", []).insert(0, card_util.card_summary(card))
        index["active_card_id"] = card["card_id"]
        self._save_index(scope, owner_id, user_id, index)
        return card

    def _save_card(self, card: dict):
        card["updated_at"] = card_util.now_iso()
        self.storage.save_card(card)
        scope = card["scope"]
        owner_id = int(card["owner_id"])
        user_id = int(card["user_id"])
        index = self._index(scope, owner_id, user_id)
        summaries = index.get("cards") or []
        summary = card_util.card_summary(card)
        for number, item in enumerate(summaries):
            if item.get("card_id") == card["card_id"]:
                summaries[number] = summary
                break
        else:
            summaries.insert(0, summary)
        index["cards"] = summaries
        self._save_index(scope, owner_id, user_id, index)

    def _tear_card(self, card: dict):
        if card.get("status") == "dead":
            raise DiceError("该角色卡已经撕毁。")
        card["status"] = "dead"
        card["dead_at"] = card_util.now_iso()
        self.storage.save_card(card)
        scope = card["scope"]
        owner_id = int(card["owner_id"])
        user_id = int(card["user_id"])
        index = self._index(scope, owner_id, user_id)
        if index.get("active_card_id") == card["card_id"]:
            index["active_card_id"] = None
        for number, item in enumerate(index.get("cards") or []):
            if item.get("card_id") == card["card_id"]:
                index["cards"][number] = card_util.card_summary(card)
                break
        self._save_index(scope, owner_id, user_id, index)

    def _list_cards(self, scope: str, owner_id: int, user_id: int) -> list:
        index = self._index(scope, owner_id, user_id)
        active_id = index.get("active_card_id")
        lines = []
        for number, item in enumerate(index.get("cards") or [], 1):
            lines.append(render.render_card_line(number, item, active_id))
        return lines

    def _group_ids_for_user(self, user_id: int) -> list:
        root = self.storage.data_dir / "cards" / "groups"
        if not root.exists():
            return []
        result = []
        for path in root.iterdir():
            if path.is_dir() and path.name.isdigit():
                if (path / str(int(user_id)) / "index.json").exists():
                    result.append(int(path.name))
        return sorted(result)

    # ---------- 日志 ----------

    def _current_log(self, group_id: int):
        state = self._group(group_id)
        log_id = state.get("log_current")
        if not log_id:
            return None
        meta = self.storage.load_log_meta(group_id, log_id)
        return meta

    def _log_entry(self, kind: str, text: str, user_id: Optional[int] = None,
                   name: str = "", msg_id: Optional[int] = None,
                   command: str = "", result: str = "", rolls=None):
        limit = int((self.storage.settings().get("log") or {}).get(
            "max_entry_chars") or 2000)
        if len(text) > limit:
            text = text[:limit] + "...[已截断]"
        entry = {"ts": card_util.now_iso(), "kind": kind, "text": text}
        if user_id is not None:
            entry["user_id"] = int(user_id)
        if name:
            entry["name"] = name
        if msg_id is not None:
            entry["msg_id"] = int(msg_id)
        if command:
            entry["command"] = command
        if result:
            entry["result"] = result
        if rolls:
            entry["rolls"] = rolls
        return entry

    @staticmethod
    def _placeholder(text: str) -> str:
        raw = text or ""
        if raw.startswith("[CQ:image"):
            return "[图片]"
        if raw.startswith("[CQ:record"):
            return "[语音]"
        if raw.startswith("[CQ:face"):
            return "[表情]"
        if raw.startswith("[CQ:file"):
            return "[文件]"
        return raw

    def observe_message(self, group_id: int, user_id: int, name: str,
                        text: str, msg_id: Optional[int] = None) -> None:
        state = self._group(group_id)
        if not state.get("enabled"):
            return
        log_id = state.get("log_current")
        if not log_id:
            return
        meta = self.storage.load_log_meta(group_id, log_id)
        if meta.get("status") != "recording":
            return
        body = self._placeholder(text)
        if not body:
            return
        self.storage.append_log(
            group_id, log_id,
            self._log_entry("user", body, user_id=user_id, name=name,
                            msg_id=msg_id))

    def record_dice_result(self, group_id: int, user_id: int, name: str,
                           command: str, text: str, result: str,
                           rolls=None) -> None:
        state = self._group(group_id)
        if not state.get("enabled"):
            return
        log_id = state.get("log_current")
        if not log_id:
            return
        meta = self.storage.load_log_meta(group_id, log_id)
        if meta.get("status") != "recording":
            return
        self.storage.append_log(
            group_id, log_id,
            self._log_entry("dice", text, user_id=user_id, name=name,
                            command=command, result=result, rolls=rolls))

    def _log_new(self, group_id: int, name: str, creator_id: int) -> str:
        name = card_util.validate_log_name(
            name, int(self._limits().get("max_log_name_len") or 32))
        state = self._group(group_id)
        if state.get("log_current"):
            raise DiceError("本群已有进行中的日志，请先 .log end 或 .log off。")
        log_id = card_util.new_log_id()
        meta = {
            "schema_version": 1,
            "log_id": log_id,
            "group_id": int(group_id),
            "name": name,
            "status": "recording",
            "creator_id": int(creator_id),
            "created_at": card_util.now_iso(),
            "ended_at": None,
            "entry_count": 0,
            "file": log_id + ".jsonl",
        }
        self.storage.save_log_meta(meta)
        state["log_current"] = log_id
        self._save_group(state)
        self.storage.append_log(
            group_id, log_id,
            self._log_entry("user", ".log new %s" % name,
                            user_id=creator_id))
        self.storage.append_log(
            group_id, log_id,
            self._log_entry("system", "日志开始: %s" % name,
                            user_id=creator_id))
        return "日志已创建: %s" % name

    def _log_on(self, group_id: int) -> str:
        meta = self._current_log(group_id)
        if not meta:
            raise DiceError("本群没有进行中的日志。")
        if meta.get("status") == "recording":
            return "日志正在记录中。"
        meta["status"] = "recording"
        self.storage.save_log_meta(meta)
        self.storage.append_log(
            group_id, meta["log_id"],
            self._log_entry("system", "日志已恢复"))
        return "日志记录已恢复。"

    def _log_off(self, group_id: int) -> str:
        meta = self._current_log(group_id)
        if not meta:
            raise DiceError("本群没有进行中的日志。")
        if meta.get("status") != "recording":
            return "日志当前未在记录。"
        meta["status"] = "paused"
        self.storage.save_log_meta(meta)
        self.storage.append_log(
            group_id, meta["log_id"],
            self._log_entry("system", "日志已暂停"))
        return "日志已暂停。"

    def _log_end(self, group_id: int) -> str:
        meta = self._current_log(group_id)
        if not meta:
            raise DiceError("本群没有进行中的日志。")
        meta["status"] = "ended"
        meta["ended_at"] = card_util.now_iso()
        self.storage.save_log_meta(meta)
        state = self._group(group_id)
        state["log_current"] = None
        self._save_group(state)
        meta = self.storage.append_log(
            group_id, meta["log_id"],
            self._log_entry("system", "日志已结束"))
        path = self.storage.log_file_path(group_id, meta["log_id"])
        return "日志已结束: %s，共 %s 条。" % (
            path.as_posix(), meta.get("entry_count", 0))

    # ---------- 指令 ----------

    def handle_command(self, parsed: ParsedCommand, *, scope: str,
                       user_id: int, display_name: str,
                       group_id: Optional[int] = None,
                       whitelist_allowed: bool = True,
                       is_admin: bool = False) -> DiceResult:
        scope = scope or "group"
        owner_id = self._owner_id(scope, group_id, user_id)
        command = parsed.command
        if scope == "group":
            if not whitelist_allowed:
                raise DiceSilent()
            state = self._group(owner_id)
            if command not in ("bot", "help") and not state.get("enabled"):
                raise DiceError(_RUNTIME_MSG)
        result = self._dispatch(
            parsed, scope=scope, owner_id=owner_id, user_id=int(user_id),
            display_name=display_name, group_id=group_id,
            whitelist_allowed=whitelist_allowed, is_admin=is_admin)
        if scope == "group" and command not in ("log", "bot", "help"):
            try:
                self.record_dice_result(
                    owner_id, int(user_id), display_name, command,
                    parsed.raw, result.private_text or result.text or "",
                    result.rolls)
            except Exception as exc:
                if self.logger:
                    self.logger.exception("骰娘日志记录失败", exc)
        return result

    def _dispatch(self, parsed, *, scope, owner_id, user_id, display_name,
                  group_id, whitelist_allowed, is_admin):
        command = parsed.command
        args = parsed.args
        if command == "help":
            return DiceResult(dice_help.render_help(args))
        if command == "bot":
            return self._cmd_bot(scope, owner_id, args, user_id,
                                 is_admin, whitelist_allowed)
        if command in ("r", "rh"):
            return self._cmd_roll(scope, owner_id, command, args, display_name)
        if command in ("ra", "rc", "rah", "rch", "rav", "rcv"):
            return self._cmd_check(scope, owner_id, command, args,
                                   user_id, display_name, is_admin)
        if command == "sc":
            return self._cmd_sc(scope, owner_id, user_id, args, display_name)
        if command == "st":
            return self._cmd_st(scope, owner_id, user_id, args, display_name)
        if command == "nn":
            return self._cmd_nn(scope, owner_id, user_id, args, display_name)
        if command == "pc":
            return self._cmd_pc(scope, owner_id, user_id, args)
        if command == "coc":
            return self._cmd_coc(args, display_name)
        if command == "setcoc":
            return self._cmd_setcoc(scope, owner_id, args, user_id,
                                   is_admin, group_id)
        if command == "set":
            return self._cmd_set(scope, owner_id, args, user_id,
                                 is_admin, group_id)
        if command == "log":
            return self._cmd_log(scope, owner_id, args, user_id,
                                 is_admin, group_id)
        return DiceResult(dice_help.render_help())


_DEFAULT_SERVICE = None


def get_dice_service(data_dir: str = "data/dice", logger=None):
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = DiceService(data_dir=data_dir, logger=logger)
    return _DEFAULT_SERVICE


def set_dice_service(service):
    global _DEFAULT_SERVICE
    _DEFAULT_SERVICE = service
    return service
