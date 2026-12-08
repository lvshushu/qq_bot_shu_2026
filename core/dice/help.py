# -*- coding: utf-8 -*-
"""V1 骰娘帮助。"""

CATEGORIES = {
    "1": "掷骰与检定：.r .rh .ra .rc .rah .rch .rav .rcv .rb .rp .sc",
    "2": "角色卡：.nn .st .pc list/show/new/tear/move",
    "3": "CoC 7版：.coc .setcoc",
    "4": "规则与开关：.set .bot",
    "5": "跑团日志：.log new/on/off/end",
}

HELP = {
    "r": "`.r [表达式] [原因]` 掷骰，默认 D100；支持 XdY、加减乘除、括号、b/p 奖励惩罚骰。",
    "rh": "`.rh [表达式] [原因]` 暗骰，结果私聊发送。",
    "ra": "`.ra [b|p][N] [困难|极难] <技能>` CoC 房规检定；支持 `技能+10`、`技能99`。",
    "rc": "`.rc ...` 同 `.ra`，但固定使用规则书房规 0。",
    "rah": "`.rah ...` 暗中检定，结果私聊发送。",
    "rch": "`.rch ...` 规则书暗中检定。",
    "rav": "`.rav <自身技能> [对手技能] @对手` 对抗检定。",
    "rcv": "`.rcv ...` 规则书对抗检定。",
    "rb": "`.rb [N] <技能>` 奖励骰检定，等同 `.ra bN 技能`。",
    "rp": "`.rp [N] <技能>` 惩罚骰检定，等同 `.ra pN 技能`。",
    "sc": "`.sc <成功损失>/<失败损失>` 理智检定，例如 `.sc 1/1d4`。",
    "st": "`.st show [属性]` / `.st <属性><值>` / `.st <属性>±<值>` / `.st del` / `.st clr`。",
    "nn": "`.nn <角色名>` 修改当前活跃卡名字；`.nn clr` 重置为 QQ 昵称。",
    "pc": "`.pc list/show/new/tear/move` 管理分群卡与私聊卡；撕卡标记 dead，不删除。",
    "pc list": "`.pc list` 查看当前作用域卡片；私聊会按群号列出各群卡。",
    "pc show": "`.pc show [群号] [角色名/序号/card_id]` 查看自己的卡；dead 卡只读。",
    "pc new": "`.pc new <角色名>` 当前作用域无活跃卡时新建。",
    "pc tear": "`.pc tear [角色名/序号/card_id]` 撕卡，状态改为 dead，数据保留。",
    "pc move": "`.pc move <目标群号>` 把当前群活跃卡移动到目标群；不是复制。",
    "coc": "`.coc [数量]` 随机生成 CoC 调查员属性，数量 1-5。",
    "setcoc": "`.setcoc` 查看房规；`.setcoc details` 列出 0-5；`.setcoc <0-5>` 设置房规。",
    "set": "`.set info` / `.set coc` / `.set <面数>` / `.set clr`；`.set dnd` V1 未开放。",
    "bot": "`.bot on` 开启运行时；`.bot off` 关闭（管理员/骰主）；`.bot` 查看状态。",
    "help": "`.help [指令]` 或 `骰娘.帮助 [分类]` 查看帮助。",
    "log": "`.log new <名>` / `.log on` / `.log off` / `.log end` 管理跑团日志。",
}


def render_help(topic: str | None = None) -> str:
    key = (topic or "").strip().lower().lstrip(".")
    if not key:
        lines = ["骰娘指令目录（V1）"]
        for number in ("1", "2", "3", "4", "5"):
            lines.append(f"{number}. {CATEGORIES[number]}")
        lines.append("回复「骰娘.帮助 1」查看掷骰与检定")
        lines.append("未开放：.en .ti .li .sn .draw .reply .jrrp 等，见开发文档")
        return "\n".join(lines)
    if key in CATEGORIES:
        return f"{key}. {CATEGORIES[key]}"
    if key == "pc":
        return HELP["pc"] + "\n" + "\n".join(
            HELP[name] for name in ("pc list", "pc show", "pc new",
                                    "pc tear", "pc move"))
    if key in HELP:
        return HELP[key]
    return "未找到该指令，发送「骰娘.帮助」查看目录。"
