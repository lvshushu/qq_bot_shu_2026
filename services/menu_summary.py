# -*- coding: utf-8 -*-
"""菜单图片的「整活」summary 池。

协议端 SnowLuma 会把 image 段的 summary 透传给 QQ 客户端，表现出来就是
图片卡片上的那行摘要文案（正常情况是「[图片]」或者群里最后一条消息）。
这里塞一批假通知，发菜单的时候随机挑一条，看着像群里出了大事。

可用 data/group/config.json 的 菜单.summaries 覆盖/增补（见 menu_def.build_menu）。
"""
import random

# 前两条是需求里点名的，其余同风格
DEFAULT_SUMMARIES = [
    "你已被移出群聊",
    "该群聊已解散",
    "你已被管理员移出本群",
    "本群因违规已被限制使用",
    "群主已将群转让给他人",
    "你已被移出群聊，且无法再次加入",
    "该群聊已开启全员禁言",
]


def random_summary(pool=None):
    """随机取一条整活 summary；pool 为空则用默认池。"""
    items = [str(x) for x in (pool or DEFAULT_SUMMARIES) if str(x).strip()]
    if not items:
        items = DEFAULT_SUMMARIES
    return random.choice(items)
