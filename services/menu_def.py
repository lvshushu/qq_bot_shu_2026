# -*- coding: utf-8 -*-
"""鼠哥菜单总览定义（菜单内容的唯一事实来源）。

两级包含关系（2026-10-16 重做）：

    L0  鼠哥菜单        本文件的 MENU_TREE —— 一张总览图，只放
                        「高频指令 + 各模块子菜单入口」
    L1  各模块子菜单    模块自己的 COMMAND_HELP / HELP_SECTIONS 渲染，
                        入口命令登记在下面的 SUBMENUS 表（画.帮助 /
                        表情包.帮助 / 梗图.帮助 / 点歌帮助 / 说说.菜单）

为什么分两级：指令越加越多，全塞进总览会变成一张几百像素高的长图，
发出去没人看。总览只负责「一眼看全 + 告诉你去哪儿看细节」。

覆盖关系（data/group/config.json 的 `菜单`，均为可选）：
    title / subtitle / footer / theme / summaries / extra_sections
注意：`菜单.sections` 自本次改版起**不再生效**（旧版本残留的过期内容），
需要完全自定义请用 `菜单.extra_sections` 追加分组，或直接改本文件。
"""

# 分组：(section, sub, items) —— sub 是该分组的子菜单入口指令
MENU_TREE = [
    {
        "section": "常用",
        "items": [
            ("鼠哥菜单", "重新发送本菜单"),
            ("今日运势", "抽今日运势签（每人每天一次）"),
            ("赞我", "求鼠哥点赞（每人每天一次）"),
            ("天气.城市", "查天气，默认北碚"),
            ("打卡", "每日打卡（仅 DOL 群）"),
        ],
    },
    {
        "section": "语音",
        "dynamic": "voice",  # items 由 data/voice_config.json 动态生成
        "items": [],
    },
    {
        "section": "网易云点歌",
        "sub": "点歌帮助",
        "items": [
            ("点歌.关键词", "搜索歌曲"),
            ("回复数字 / 下一页 / 取消", "选歌、翻页、退出（60 秒超时）"),
            ("登录状态", "查看网易云登录状态"),
        ],
    },
    {
        "section": "生图",
        "sub": "画.帮助",
        "items": [
            ("画.内容", "文生图（默认动漫画风）"),
            ("画.<张数> 内容", "一次多张（上限 4 张）"),
            ("画.改. / 画.视频. / 画.动.", "图生图 / 文生视频 / 图生视频"),
            ("画.队列 / 画.状态", "排队情况与显存状态"),
        ],
    },
    {
        "section": "表情包",
        "sub": "表情包.帮助",
        "items": [
            ("表情包.情绪", "生成疯鼠表情包（Q 版/配文自动随机）"),
            ("表情包.列表", "查看全部情绪与别名"),
        ],
    },
    {
        "section": "梗图",
        "sub": "梗图.帮助",
        "items": [
            ("摸头 / 丢 / 吃 @某人", "55 个模板；梗图.帮助 看预览"),
            ("梗图.列表", "文字清单与别名"),
        ],
    },
    {
        "section": "B 站",
        "items": [
            ("解析.BV号 / 链接", "视频信息 + 音视频直链"),
            ("解析音频.BV号", "下载音频转 mp3 传到群文件"),
        ],
    },
    {
        "section": "造假（整活）",
        "items": [
            ("造假群.QQ 昵称 消息 ... @群", "伪造多人群聊合并转发"),
            ("造假私.QQ 昵称 消息 ...", "伪造私聊记录（仅私聊）"),
            ("造假极简.消息1 消息2", "同一个人连发多条"),
        ],
    },
    {
        "section": "说说（管理员·私聊）",
        "sub": "说说.菜单",
        "items": [
            ("说说.状态", "开关 / 素材群 / 下次发布时间"),
            ("说说.预览 / 说说.立即发", "选稿预览 / 立刻发空间"),
        ],
    },
    {
        "section": "骰娘",
        "items": [
            (".r 表达式", "通用掷骰（默认 D100）"),
            (".ra 技能", "CoC 检定；.sc 1/1d4 理智检定"),
            (".st 属性值", "录入当前群角色卡"),
            (".pc list / .pc tear", "分群卡管理；撕卡标记死亡"),
            ("骰娘.帮助", "完整指令目录"),
        ],
    },
    {
        "section": "群管理",
        "items": [
            ("启用功能.X / 删除功能.X", "增删本群功能白名单"),
            ("启用全部功能 / 禁用全部功能", "一键全开 / 全关"),
            ("重新渲染菜单", "管理员私聊重新生成菜单图"),
        ],
    },
]

# 二级菜单登记表：谁提供、入口指令是什么、图片落在哪个目录。
SUBMENUS = [
    {"name": "生图", "command": "画.帮助",
     "source": "core/draw_cmd.COMMAND_HELP",
     "output_dir": "data/output/menu/draw"},
    {"name": "表情包", "command": "表情包.帮助",
     "source": "core/sticker.HELP_SECTIONS",
     "output_dir": "data/output/menu/sticker"},
    {"name": "梗图", "command": "梗图.帮助",
     "source": "core/meme.render_grid",
     "output_dir": "data/output/menu/meme"},
    {"name": "网易云点歌", "command": "点歌帮助",
     "source": "modules/netease_music_helper._show_help",
     "output_dir": ""},
    {"name": "说说管理", "command": "说说.菜单",
     "source": "services/qzone_commands.COMMAND_HELP",
     "output_dir": "data/output/menu/qzone"},
]

DEFAULT_TITLE = "鼠哥指令菜单"
DEFAULT_SUBTITLE = "总览 · 细节看对应子菜单"
DEFAULT_FOOTER = "疯鼠 Bot · 随时发「鼠哥菜单」回看"

# 语音分组的兜底条目（voice_config.json 读不到时用）
_VOICE_FALLBACK = [("七七说.内容", "合成「七七说」语音")]


def _voice_items(voices):
    items = [(("%s.内容" % v), "合成「%s」语音" % v) for v in (voices or [])]
    return items or list(_VOICE_FALLBACK)


def build_menu(voices=None, overrides=None):
    """生成 render_menu 用的菜单结构（dict）。

    voices:    data/voice_config.json 的键列表（语音分组动态生成）
    overrides: data/group/config.json 的 `菜单` 字典（可选覆盖）
    """
    ov = overrides if isinstance(overrides, dict) else {}
    sections = []

    for sec in MENU_TREE:
        raw_items = list(sec.get("items") or [])
        if sec.get("dynamic") == "voice":
            raw_items = _voice_items(voices)
        if not raw_items:
            continue
        sections.append({
            "section": sec["section"],
            "sub": sec.get("sub"),
            "items": [{"cmd": c, "desc": d} for c, d in raw_items],
        })

    for extra in (ov.get("extra_sections") or []):
        if not isinstance(extra, dict) or not extra.get("items"):
            continue
        items = []
        for it in extra["items"]:
            if isinstance(it, dict) and it.get("cmd"):
                items.append({"cmd": it["cmd"], "desc": it.get("desc", "")})
            elif isinstance(it, (list, tuple)) and len(it) == 2:
                items.append({"cmd": it[0], "desc": it[1]})
        if items:
            sections.append({"section": extra.get("section", "自定义"),
                             "sub": extra.get("sub"), "items": items})

    return {
        "title": ov.get("title") or DEFAULT_TITLE,
        "subtitle": ov.get("subtitle") or DEFAULT_SUBTITLE,
        "footer": ov.get("footer") or DEFAULT_FOOTER,
        "theme": ov.get("theme") or "dark",
        "summaries": ov.get("summaries") or None,
        "sections": sections,
    }


def command_count(menu_config):
    """菜单里的指令条数（分组数与条数，供测试/文档使用）。"""
    sections = (menu_config or {}).get("sections") or []
    return sum(len(s.get("items") or []) for s in sections)


def submenu_commands():
    """全部二级菜单入口指令。"""
    return [s["command"] for s in SUBMENUS]
