# -*- coding: utf-8 -*-
"""骰娘 FeatureRoute 适配：只做上下文转换与消息发送。"""
from __future__ import annotations

import asyncio

from core.dice.commands import parse_command
from core.dice.expr import DiceError
from services.dice_service import get_dice_service
from services.dice_types import DiceSilent


def _bot_qq(ctx) -> int:
    try:
        return int(ctx.bot_qq or 0)
    except (TypeError, ValueError):
        return 0


def _display_name(ctx) -> str:
    sender = (ctx.data or {}).get("sender") or {}
    return (sender.get("card") or sender.get("nickname")
            or str(ctx.user_id))


def _is_admin(ctx) -> bool:
    sender = (ctx.data or {}).get("sender") or {}
    return sender.get("role") in ("owner", "admin")


def _whitelist_allowed(ctx) -> bool:
    funcs = (ctx.config or {}).get("功能") or {}
    values = funcs.get("骰娘") or []
    target = int(ctx.chat_id)
    for value in values:
        try:
            if int(value) == target:
                return True
        except (TypeError, ValueError):
            continue
    return False


async def _send_group(ctx, text: str):
    if not text:
        return
    await ctx.b_s.sendmessage_group_async(
        ctx.chat_id, ctx.b_s.message_chain_make(text))


async def _send_private(ctx, target_id: int, text: str):
    if not text or not target_id:
        return
    await ctx.b_s.sendmeassage_friend_async(
        int(target_id), ctx.b_s.message_chain_make(text))


async def observe_group(ctx) -> bool:
    if not _whitelist_allowed(ctx):
        return False
    service = get_dice_service(logger=ctx.logger)
    if not service.is_enabled(ctx.chat_id):
        return False
    try:
        await asyncio.to_thread(
            service.observe_message,
            int(ctx.chat_id), int(ctx.user_id), _display_name(ctx),
            ctx.raw_message, (ctx.data or {}).get("message_id"))
    except Exception as exc:
        if ctx.logger:
            ctx.logger.exception("骰娘日志观察失败", exc)
    return False


async def handle_group_command(ctx) -> bool:
    parsed = parse_command(ctx.raw_message, _bot_qq(ctx))
    if parsed is None:
        return False
    if not _whitelist_allowed(ctx):
        return False
    service = get_dice_service(logger=ctx.logger)
    try:
        result = await asyncio.to_thread(
            service.handle_command,
            parsed,
            scope="group",
            user_id=int(ctx.user_id),
            display_name=_display_name(ctx),
            group_id=int(ctx.chat_id),
            whitelist_allowed=True,
            is_admin=_is_admin(ctx),
        )
    except DiceSilent:
        return False
    except DiceError as exc:
        await _send_group(ctx, str(exc))
        return True
    except Exception as exc:
        if ctx.logger:
            ctx.logger.exception("骰娘指令处理失败", exc)
        await _send_group(ctx, "骰娘处理失败，请稍后重试。")
        return True

    if result.private_text:
        target = result.private_target or int(ctx.user_id)
        try:
            await _send_private(ctx, target, result.private_text)
        except Exception as exc:
            if ctx.logger:
                ctx.logger.exception("骰娘私聊发送失败", exc)
            await _send_group(
                ctx, result.private_fail_text
                or "暗骰结果私聊发送失败，请先添加骰娘为好友。")
            return True
    await _send_group(ctx, result.text)
    return True


async def handle_private_command(ctx) -> bool:
    parsed = parse_command(ctx.raw_message, _bot_qq(ctx))
    if parsed is None:
        return False
    service = get_dice_service(logger=ctx.logger)
    try:
        result = await asyncio.to_thread(
            service.handle_command,
            parsed,
            scope="private",
            user_id=int(ctx.user_id),
            display_name=_display_name(ctx),
            group_id=None,
            whitelist_allowed=True,
            is_admin=False,
        )
    except DiceError as exc:
        await _send_private(ctx, int(ctx.user_id), str(exc))
        return True
    except Exception as exc:
        if ctx.logger:
            ctx.logger.exception("骰娘私聊指令处理失败", exc)
        await _send_private(ctx, int(ctx.user_id),
                            "骰娘处理失败，请稍后重试。")
        return True
    await _send_private(ctx, result.private_target or int(ctx.user_id),
                        result.private_text or result.text)
    return True
