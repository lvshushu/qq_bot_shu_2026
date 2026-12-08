# -*- coding: utf-8 -*-
from dataclasses import dataclass, field
from typing import Optional


class DiceSilent(Exception):
    """未启用群：不认领、不回复、不记录。"""


SUCCESS_LEVELS = {"大成功", "极难成功", "困难成功", "成功"}
DEAD_MSG = "角色卡已撕毁，请使用 .pc new 新建，或 .pc show 查看存档。"
NO_ACTIVE_MSG = "当前作用域没有活跃角色卡，请先使用 .pc new 或 .st 创建。"
RUNTIME_MSG = "骰娘未启用。发送 .bot on 开启。"


@dataclass
class DiceResult:
    text: Optional[str] = None
    private_text: Optional[str] = None
    private_target: Optional[int] = None
    private_fail_text: Optional[str] = None
    rolls: list = field(default_factory=list)
