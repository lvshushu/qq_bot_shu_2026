# -*- coding: utf-8 -*-
"""角色卡结构、属性归一化与显示。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import secrets

from core.dice.expr import DiceError


_DATA_PATH = Path(__file__).resolve().parent / "data" / "coc_attributes.json"
_ORDER = []
_ALIASES = {}
_ALIASES_LOWER = {}


def _load():
    global _ORDER, _ALIASES, _ALIASES_LOWER
    if _ORDER:
        return
    with _DATA_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    _ORDER = list(data.get("order") or [])
    _ALIASES = dict(data.get("aliases") or {})
    _ALIASES_LOWER = {str(k).lower(): v for k, v in _ALIASES.items()}


def attribute_order() -> list:
    _load()
    return list(_ORDER)


def normalize_attribute(name: str) -> str:
    _load()
    raw = (name or "").strip()
    if not raw:
        raise DiceError("属性名不能为空。")
    if raw in _ORDER:
        return raw
    return _ALIASES.get(raw) or _ALIASES_LOWER.get(raw.lower()) or raw


def validate_attribute_name(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        raise DiceError("属性名不能为空。")
    if len(raw) > 32:
        raise DiceError("属性名过长。")
    if any(ch in raw for ch in "\r\n\t"):
        raise DiceError("属性名不能包含换行或制表符。")
    return raw


def validate_role_name(name: str, max_len: int = 32) -> str:
    raw = (name or "").strip()
    if not raw:
        raise DiceError("角色名不能为空。")
    if len(raw) > max_len:
        raise DiceError("角色名过长。")
    if re.search(r"\s", raw):
        raise DiceError("角色名不能包含空白。")
    return raw


def validate_log_name(name: str, max_len: int = 32) -> str:
    raw = (name or "").strip()
    if not raw:
        raise DiceError("日志名不能为空。")
    if len(raw) > max_len:
        raise DiceError("日志名过长。")
    if any(ch in raw for ch in '/\\:*?"<>|') or re.search(r"[\x00-\x1f]", raw):
        raise DiceError("日志名包含非法字符。")
    return raw


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_card_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = "".join(secrets.choice("0123456789abcdefghijklmnopqrstuvwxyz")
                     for _ in range(4))
    return f"c-{stamp}-{suffix}"


def new_log_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = "".join(secrets.choice("0123456789abcdefghijklmnopqrstuvwxyz")
                     for _ in range(4))
    return f"{stamp}-{suffix}"


def new_card(card_id: str, scope: str, owner_id: int, user_id: int,
             name: str, attributes: dict) -> dict:
    now = now_iso()
    return {
        "schema_version": 1,
        "card_id": card_id,
        "scope": scope,
        "owner_id": int(owner_id),
        "user_id": int(user_id),
        "name": name,
        "status": "active",
        "attributes": attributes,
        "created_at": now,
        "updated_at": now,
        "dead_at": None,
    }


def card_summary(card: dict) -> dict:
    return {
        "card_id": card["card_id"],
        "name": card.get("name") or "",
        "status": card.get("status") or "active",
        "updated_at": card.get("updated_at") or now_iso(),
    }


def sorted_attributes(attributes: dict) -> list:
    order = attribute_order()
    known = [(name, attributes[name]) for name in order if name in attributes]
    extra = [(name, value) for name, value in attributes.items()
             if name not in order]
    return known + extra


def format_attributes(attributes: dict, only: str | None = None) -> str:
    if only:
        key = normalize_attribute(only)
        if key not in attributes:
            raise DiceError("未找到属性「%s」。" % key)
        return f"{key}: {attributes[key]}"
    parts = [f"{name}: {value}" for name, value in sorted_attributes(attributes)]
    return "  ".join(parts) if parts else "（空角色卡）"
