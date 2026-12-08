# -*- coding: utf-8 -*-
"""V1 指令解析与别名归一化。"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional

from core.dice.expr import split_expression_reason


@dataclass
class ParsedCommand:
    command: str
    args: str
    raw: str


_ALIASES = {
    "roll": "r",
    "rb": "ra",
    "rab": "ra",
    "rp": "ra",
    "rap": "ra",
}

_KNOWN = {
    "r", "rh", "ra", "rc", "rah", "rch", "rav", "rcv",
    "sc", "st", "nn", "pc", "coc", "setcoc", "set", "bot",
    "help", "log",
}


def _strip_at_prefix(text: str, bot_qq: int) -> str:
    raw = text.lstrip()
    if bot_qq:
        prefix = f"[CQ:at,qq={bot_qq}]"
        if raw.startswith(prefix):
            return raw[len(prefix):].lstrip()
    return raw


def parse_command(raw_message: str, bot_qq: int = 0) -> Optional[ParsedCommand]:
    raw = _strip_at_prefix(raw_message or "", bot_qq)
    if raw.startswith("骰娘.帮助"):
        return ParsedCommand("help", raw[len("骰娘.帮助"):].strip(), raw)
    if not raw or raw[0] not in ".。":
        return None
    body = raw[1:].lstrip()
    if not body:
        return None
    parts = body.split(None, 1)
    token = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    lowered = token.lower()

    if lowered in _ALIASES:
        command = _ALIASES[lowered]
        if lowered in ("rb", "rab"):
            rest = ("b " + rest).strip()
        elif lowered in ("rp", "rap"):
            rest = ("p " + rest).strip()
        return ParsedCommand(command, rest, raw)

    numbered = re.match(r"^(rb|rab|rp|rap)(\d+)$", lowered)
    if numbered:
        mode = "b" if numbered.group(1) in ("rb", "rab") else "p"
        rest = ("%s%s %s" % (mode, numbered.group(2), rest)).strip()
        return ParsedCommand("ra", rest, raw)

    if lowered in _KNOWN:
        return ParsedCommand(lowered, rest, raw)

    if lowered.startswith("r") and len(lowered) > 1:
        tail = token[1:]
        if tail[:1].isdigit() or tail[:1].lower() == "d":
            return ParsedCommand("r", (tail + (" " + rest if rest else "")).strip(), raw)

    return ParsedCommand("unknown", body, raw)


def split_reason(args: str) -> tuple[str, str]:
    return split_expression_reason(args)


def extract_at_target(args: str) -> tuple[str, Optional[int]]:
    """返回 (去掉 @ 目标后的参数, 目标QQ)。"""
    text = args or ""
    matches = list(re.finditer(r"\[CQ:at,qq=(\d+)\]", text))
    if matches:
        match = matches[-1]
        target = int(match.group(1))
        return (text[:match.start()] + text[match.end():]).strip(), target
    matches = list(re.finditer(r"(?:^|\s)@(\d+)", text))
    if matches:
        match = matches[-1]
        target = int(match.group(1))
        return (text[:match.start()] + text[match.end():]).strip(), target
    return text.strip(), None


def take_option(args: str, name: str) -> tuple[str, bool]:
    pattern = re.compile(r"(?:^|\s)--%s(?:\s|$)" % re.escape(name))
    if pattern.search(args or ""):
        return pattern.sub(" ", args).strip(), True
    return (args or "").strip(), False
