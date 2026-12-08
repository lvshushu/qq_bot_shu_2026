# -*- coding: utf-8 -*-
"""生图指令解析器（2026-10-13 新增，目标 4：完善并规范生图指令）。

从 core/draw_handler.py 里抽出来的纯解析逻辑。以前「张数 / 画风 / 指令校验」
混在 submit_draw 里，导致过「只认第一个 token 的画风」这类 bug；现在集中在此，
可离线单测。

指令语法（whitespace 分隔的**前置指令词**，其余全部当内容）：

    画.<内容>                          文生图，默认画风
    画.<张数> <内容>                    一次多张（上限由配置决定）
    画.<画风> <内容>                    动漫 / 写实 / 油画 / 素描 / 线稿 / pony ...
    画.模型.<别名> <内容>               指定底模
    画.比例.<竖|横|方> <内容>           指定画幅
    画.改.<内容>       [+ 附图]         图生图
    画.视频.<内容>                      文生视频 → GIF
    画.动.<内容>       [+ 附图]         图生视频 → GIF
    画.队列 / 画.状态 / 画.帮助
    画.取消.<任务号>

指令词之外的「点号」全部保留在内容里（`画.猫.在窗台` 的内容是 `猫.在窗台`）。
"""
import re

# 画风别名 -> 路由键（与 services/deepseek_service.py 的 style 取值对齐）
STYLE_ALIAS = {
    "动漫": "anime", "anime": "anime", "二次元": "anime",
    "写实": "realistic", "realistic": "realistic", "照片": "realistic",
    "油画": "painting", "painting": "painting", "水彩": "painting",
    "素描": "anime_pencil", "pencil": "anime_pencil",
    "anime_pencil": "anime_pencil", "线稿": "anime_pencil",
    "pony": "pony", "小马": "pony",
    "sd15": "sd15", "sd1.5": "sd15", "轻量": "sd15",
}

RATIO_ALIAS = {
    "竖": "竖", "portrait": "竖",
    "横": "横", "landscape": "横",
    "方": "方", "square": "方",
}

MODES = {"改": "i2i", "视频": "video", "动": "i2v"}
SUBS = ("队列", "状态", "帮助", "取消", "模型", "质量", "默认模型")

_RE_COUNT = re.compile(r"^\s*(\d+)(?=[\s.]|$)")
# 画风只匹配「别名表里真实存在的词」，按长度倒序，避免 `画.动漫.猫` 被当成
# 一个叫「动漫.猫」的画风名（旧版把点号也算进 token，导致画风丢失）。
_STYLE_ALT = "|".join(re.escape(k) for k in sorted(STYLE_ALIAS, key=len, reverse=True))
_RE_STYLE = re.compile(r"^\s*(" + _STYLE_ALT + r")(?=[\s.]|$)")
# 注意：所有指令词都允许点号两侧带空格 —— 中文输入法下「画.质量. 设置. 极高」
# 这种写法非常常见，早期版本不容错，会把整串当成提示词去生图（真机踩过）。
_RE_MODEL = re.compile(r"^\s*模型\s*[.:]\s*([A-Za-z0-9_\-]{1,64})(?=[\s.]|$)")
_RE_RATIO = re.compile(r"^\s*比例\s*[.:]\s*([A-Za-z一-龥]{1,9})(?=[\s.]|$)")
_RE_MODE = re.compile(r"^\s*(改|视频|动)\s*[.:]\s*")
_RE_QUALITY = re.compile(r"^\s*质量\s*[.:]\s*([^\s.]{1,8})(?=[\s.]|$)")

# 子命令：必须是「整条消息就是它」（\Z 锚定），按从具体到宽泛排序
_SUB_PATTERNS = [
    (re.compile(r"^\s*取消\s*[.:]\s*(\S+)\s*\Z"), "取消"),
    (re.compile(r"^\s*质量\s*[.:]\s*设置\s*[.:]\s*(\S+)\s*\Z"), "质量设置"),
    (re.compile(r"^\s*默认模型\s*[.:]\s*设置\s*[.:]\s*(\S+)\s*\Z"), "默认模型设置"),
    (re.compile(r"^\s*(队列|状态|帮助)\s*[.]?\s*\Z"), "generic"),
    (re.compile(r"^\s*模型\s*[.]?\s*\Z"), "模型"),
    (re.compile(r"^\s*质量\s*[.]?\s*\Z"), "质量"),
    (re.compile(r"^\s*默认模型\s*[.]?\s*\Z"), "默认模型"),
]


DIRECTIVE_HINTS = {
    "质量": "画.质量 查看默认档位；画.质量.设置.<快|标准|高|极高> 改默认；"
            "画.质量.<档位> <内容> 只改这一次",
    "默认模型": "画.默认模型 查看；画.默认模型.设置.<别名> 修改（别名见 画.模型）",
    "模型": "画.模型.<别名> <内容>（先用 画.模型 看有哪些别名）",
    "比例": "画.比例.<竖|横|方> <内容>",
    "队列": "画.队列（查看排队中的任务）",
    "状态": "画.状态（队列 + 显存 + 最近调度事件）",
    "帮助": "画.帮助（显示指令菜单图）",
    "取消": "画.取消.<任务号>",
    "设置": "画.质量.设置.<档位> 或 画.默认模型.设置.<别名>",
}


class DrawCmd:
    __slots__ = ("ok", "action", "content", "count", "style", "model", "ratio",
                 "mode", "sub", "cancel_id", "error", "quality", "sub_arg")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))
        if self.ok is None:
            self.ok = False
        if self.count is None:
            self.count = 1
        if self.mode is None:
            self.mode = "t2i"

    def __repr__(self):
        return ("DrawCmd(ok=%r action=%r count=%r style=%r model=%r ratio=%r "
                "mode=%r quality=%r sub=%r sub_arg=%r content=%r error=%r)"
                % (self.ok, self.action, self.count, self.style, self.model,
                   self.ratio, self.mode, self.quality, self.sub, self.sub_arg,
                   self.content, self.error))


def strip_prefix(raw):
    """判断是否生图指令并去掉前缀。返回 (is_cmd, rest, force_mode)。"""
    m = (raw or "").strip()
    if m == "画":
        return True, "", None
    if m.startswith("画."):
        return True, m[2:], None
    for prefix, mode in (("画改.", "i2i"), ("画视频.", "video"), ("画动.", "i2v")):
        if m.startswith(prefix):
            return True, m[len(prefix):], mode
    return False, "", None


def parse(raw, max_images=4, default_images=1):
    """解析一条生图指令。返回 DrawCmd。"""
    is_cmd, rest, force_mode = strip_prefix(raw)
    if not is_cmd:
        return DrawCmd(ok=False, action="none", error="not_a_draw_command")
    # 归一化：把点号/冒号后面的空白吃掉（`质量. 设置. 极高` -> `质量.设置.极高`）
    rest = re.sub(r"([.．:：])\s+", r"\1", rest or "")
    mode = force_mode or "t2i"
    count = None
    style = None
    model = None
    ratio = None
    sub = None
    cancel_id = None
    quality = None
    sub_arg = None

    # 子命令优先：整条消息就是它才算
    for _pat, _kind in _SUB_PATTERNS:
        _m = _pat.match(rest)
        if not _m:
            continue
        if _kind == "取消":
            sub, cancel_id = "取消", _m.group(1)
        elif _kind == "质量设置":
            sub, sub_arg = "质量", _m.group(1)
        elif _kind == "默认模型设置":
            sub, sub_arg = "默认模型", _m.group(1)
        elif _kind == "generic":
            sub = _m.group(1)
        else:
            sub = _kind
        return DrawCmd(ok=True, action=sub, sub=sub, sub_arg=sub_arg,
                       cancel_id=cancel_id, mode=mode)

    while True:
        m = _RE_MODE.match(rest)
        if m:
            mode = MODES[m.group(1)]
            rest = rest[m.end():]
            continue
        m = _RE_QUALITY.match(rest)
        if m:
            quality = m.group(1)
            rest = rest[m.end():]
            continue
        m = _RE_MODEL.match(rest)
        if m:
            model = m.group(1)
            rest = rest[m.end():]
            continue
        m = _RE_RATIO.match(rest)
        if m and m.group(1).lower() in RATIO_ALIAS:
            ratio = RATIO_ALIAS[m.group(1).lower()]
            rest = rest[m.end():]
            continue
        m = _RE_COUNT.match(rest)
        if m:
            count = int(m.group(1))
            rest = rest[m.end():]
            continue
        m = _RE_STYLE.match(rest)
        if m and m.group(1) in STYLE_ALIAS:
            style = STYLE_ALIAS[m.group(1)]
            rest = rest[m.end():]
            continue
        break

    content = rest.lstrip(". \t\r\n").strip()

    if sub:
        return DrawCmd(ok=True, action=sub, sub=sub, cancel_id=cancel_id,
                       content=content, model=model, mode=mode, quality=quality)

    if count is None:
        count = int(default_images or 1)
    count = max(1, min(int(count), int(max_images or 1)))

    if not content:
        if mode == "i2i":
            return DrawCmd(ok=False, action="error", mode=mode,
                           quality=quality, error="图生图需要内容：画.改.<描述>")
        return DrawCmd(ok=False, action="usage", mode=mode, quality=quality,
                       error="缺少内容")

    # 兜底：内容开头就是指令词，说明用户想用子命令但没写对（例如 `画.质量 设置 极高`），
    # 直接给指路提示，别把指令串当提示词去生图。
    _head = content.split()[0].strip(".．")
    if _head in DIRECTIVE_HINTS and len(content) <= 24:
        return DrawCmd(ok=False, action="hint", mode=mode, content=content,
                       quality=quality, error=DIRECTIVE_HINTS[_head])

    return DrawCmd(ok=True, action=mode, content=content, count=count, style=style,
                   model=model, ratio=ratio, mode=mode, quality=quality)


HELP_LINES = [
    "画.<内容>              文生图（默认画风）",
    "画.<数量> <内容>        一次多张，上限 4",
    "画.动漫|写实|油画|素描|线稿|pony|sd15 <内容>  指定画风",
    "画.质量.快|标准|高|极高 <内容>   本次出图精细度",
    "画.模型.<别名> <内容>   指定底模（画.模型 查看别名）",
    "画.比例.竖|横|方 <内容> 指定画幅",
    "画.改.<描述> + 附图    图生图（可先发指令、再单独发图）",
    "画.视频.<描述>         文生视频（GIF）",
    "画.动.<描述> + 附图    图生视频（GIF）",
    "画.队列 / 画.状态 / 画.取消.<任务号> / 画.帮助",
    "画.质量 / 画.质量.设置.<档位>       查看 / 改默认精细度（管理员）",
    "画.默认模型 / 画.默认模型.设置.<别名>  查看 / 改默认模型（管理员）",
]


# 菜单（画.帮助 渲染成图片时用）：(分组, [(命令, 说明), ...])
COMMAND_HELP = [
    ("基础", [
        ("画.<内容>", "文生图（默认画风）"),
        ("画.<数量> <内容>", "一次多张，上限 4"),
        ("画.比例.竖/横/方 <内容>", "指定画幅"),
        ("画.帮助", "显示这张菜单图"),
    ]),
    ("画风与模型", [
        ("画.动漫/写实/油画/素描/线稿/pony/sd15 <内容>", "指定画风"),
        ("画.模型.<别名> <内容>", "指定底模"),
        ("画.模型", "列出全部画风路由与模型别名"),
        ("画.质量.快/标准/高/极高 <内容>", "调整本次出图步数"),
    ]),
    ("改图与视频", [
        ("画.改.<描述> + 附图", "图生图（可先发指令再单独发图）"),
        ("画.视频.<描述>", "文生视频，输出 GIF"),
        ("画.动.<描述> + 附图", "图生视频，输出 GIF"),
        ("画改./画视频./画动.", "上面三条的简写前缀"),
    ]),
    ("队列", [
        ("画.队列", "查看排队中的任务"),
        ("画.状态", "队列 + 显存 + 最近调度事件"),
        ("画.取消.<任务号>", "取消排队任务"),
    ]),
    ("默认值（管理员）", [
        ("画.质量", "查看默认精细度"),
        ("画.质量.设置.<档位>", "改默认精细度"),
        ("画.默认模型", "查看默认模型"),
        ("画.默认模型.设置.<别名>", "改默认模型"),
    ]),
]


def command_menu():
    """给 services.menu_render.render_menu 用的菜单结构。"""
    return {"title": "生图指令菜单",
            "sections": [{"section": name,
                          "items": [{"cmd": cmd, "desc": desc} for cmd, desc in items]}
                         for name, items in COMMAND_HELP]}
