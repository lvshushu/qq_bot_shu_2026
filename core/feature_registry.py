# -*- coding: utf-8 -*-
"""轻量 Feature Registry：按 priority 顺序认领一条消息。

设计目标：
- 群/私聊适配器只构建上下文并交给 registry，不再写业务 if 链；
- 顺序由 priority 显式声明，替代“代码里谁写在前面”；
- 不引入 DI 容器/事件总线，保持个人项目可读性。
"""
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Tuple


@dataclass
class MessageContext:
    data: dict
    config: dict
    chat_type: str
    chat_id: int
    user_id: int
    raw_message: str = ""
    raw_message_list: list = field(default_factory=list)
    b_s: Any = None
    logger: Any = None
    bot_qq: int = 0
    extra: dict = field(default_factory=dict)


@dataclass
class FeatureRoute:
    name: str
    priority: int
    handler: Callable[[MessageContext], Awaitable[bool]]
    channels: Tuple[str, ...] = ("group", "private")
    enabled: Optional[Callable[[MessageContext], bool]] = None


class FeatureRegistry:
    def __init__(self):
        self._routes: List[FeatureRoute] = []

    def register(self, route: FeatureRoute) -> FeatureRoute:
        self._routes.append(route)
        return route

    def routes(self, channel: str) -> List[FeatureRoute]:
        items = [r for r in self._routes if channel in r.channels]
        return sorted(items, key=lambda r: r.priority)

    async def dispatch(self, ctx: MessageContext) -> Tuple[bool, Optional[str]]:
        """返回 (是否认领, 认领的 route 名)。第一个返回 True 的 route 结束分发。"""
        for route in self.routes(ctx.chat_type):
            if route.enabled and not route.enabled(ctx):
                continue
            if await route.handler(ctx):
                return True, route.name
        return False, None
