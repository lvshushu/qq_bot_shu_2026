# -*- coding: utf-8 -*-
"""梗图：把 QQ 头像贴进静态模板，输出 JPG/PNG/GIF。

移植自旧项目 moudles/emoj_moudle/tool.py（母体素材已复制到 assets/meme/）。
2026-11-02 扩充：从 Dituon/petpet-templates 移植 15 个单头像模板，
以及 6 个双头像 / 坐标盒旋转 / 静态叠图模板（共 55 个）；
`梗图.帮助` 改为合并转发（用法文本 + 缩略图网格）。
与 AI「疯鼠表情包」（core/sticker.py，前缀 表情包）是两套独立功能。

指令：
    群里：摸头 @某人 / 丢.2 @某人（裸指令必须带 @）
    群里或私聊：梗图.摸头 / 梗图.丢.2 / 梗图.帮助 / 梗图.列表
    多结果模板序号从 1 开始；默认第 1 张。
功能开关：data/group/config.json -> 功能["梗图"]
"""
import asyncio
import math
import os
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime

import requests
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSET_DIR = os.path.join(ROOT, "assets", "meme")
OUTPUT_DIR = os.path.join(ROOT, "data", "output", "meme")
AVATAR_DIR = os.path.join(OUTPUT_DIR, "avatar")
MENU_DIR = "data/output/menu/meme"

AVATAR_TTL_SEC = 6 * 3600
RESULT_KEEP_DAYS = 7
AVATAR_URL = "https://q1.qlogo.cn/g?b=qq&nk={}&s=640"
AVATAR_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) qq_bot_shu_2026"

PREFIX = "梗图"
_SUB = {"帮助": "help", "菜单": "help", "列表": "list"}
_SEP = ".:, \t"

# 别名借鉴 Petpet 的 alias / meme-generator 的 keywords：
# 只做同义收敛，不新增模板数量。
ALIASES = {
    "扔": "丢", "甩": "丢",
    "摸摸": "摸头", "摸摸头": "摸头", "rua": "摸头",
    "撸": "摸", "揉": "摸",
    "拍拍": "拍",
    "点赞": "赞",
    "踹": "踢",
    "揍": "打",
    "锤": "敲",
    "贴": "贴贴", "蹭": "贴贴",
    "看": "看到",
    "吃掉": "吃",
    "吞掉": "吞",
    "顶": "玩",
    "敲黑板": "讲课",
    "小恐龙": "恐龙",
    "举起": "举高高", "抱抱": "抱",
    "垃圾桶": "垃圾", "探头": "垃圾",
    "重锤": "大锤", "锤子": "大锤",
    "寻狗": "寻狗启事",
    "么么哒": "么么",
    "黑胶": "唱片",
    "亲亲": "亲", "热吻": "亲", "kiss": "亲",
    "prpr": "蹭蹭", "蹭一蹭": "蹭蹭",
    "支柱": "精神支柱",
    "应援": "举牌", "举牌牌": "举牌",
    "要我一直": "一直",
    "加载": "加载中",
}


@dataclass(frozen=True)
class AvatarReq:
    size: tuple
    pos: tuple
    angle: float = 0
    expand: bool = False
    avatar: int = 0
    box_angle: float = 0
    box_origin: str = "DEFAULT"


@dataclass(frozen=True)
class OutputSpec:
    frames: tuple
    ops: object
    mode: str = "direct"          # direct / white / white_top
    ext: str = "gif"
    duration: int = 100
    frame_resize: tuple = None
    pick_random: bool = False
    canvas_size: tuple = None


@dataclass(frozen=True)
class CommandSpec:
    avatar_size: tuple
    clip: bool
    outputs: tuple
    second_size: tuple = None
    second_clip: bool = False


@dataclass
class MemeReq:
    action: str = "none"
    command: str = None
    index: int = 0
    target_qq: int = None
    target2_qq: int = None
    explicit: bool = False
    error: str = None
    raw: str = None
    ok: bool = False


def _asset(name):
    return os.path.join(ASSET_DIR, name)


def _frames(dirname, prefix, count, ext):
    return tuple(os.path.join(ASSET_DIR, dirname, "%s%d.%s" % (prefix, i, ext))
                 for i in range(1, count + 1))


def _dir_frames(dirname):
    path = os.path.join(ASSET_DIR, dirname)
    names = sorted(n for n in os.listdir(path)
                   if os.path.isfile(os.path.join(path, n)))
    return tuple(os.path.join(path, n) for n in names)


PETPET_DIR = os.path.join(ASSET_DIR, "petpet")


def _petpet_frames(name, count):
    return tuple(os.path.join(PETPET_DIR, name, "%d.png" % i)
                 for i in range(count))


def _op(size, pos, angle=0, expand=False, avatar=0,
        box_angle=0, box_origin="DEFAULT"):
    return AvatarReq(size=tuple(size), pos=tuple(pos), angle=angle,
                     expand=expand, avatar=avatar, box_angle=box_angle,
                     box_origin=box_origin)


def _box_ops(positions, count=None):
    ops = []
    for pos in positions:
        if not pos or len(pos) < 4 or pos[2] <= 0 or pos[3] <= 0:
            ops.append(())
        else:
            ops.append((_op((pos[2], pos[3]), (pos[0], pos[1])),))
    if count and len(ops) < count:
        ops.extend([ops[-1]] * (count - len(ops)))
    return tuple(ops)


def _same(op):
    return (op,)


def _per(*ops):
    out = []
    for item in ops:
        if item is None:
            out.append(())
        elif isinstance(item, AvatarReq):
            out.append((item,))
        else:
            out.append(tuple(item))
    return tuple(out)


# --------------------------------------------------------------------------
# 模板表（坐标/尺寸/帧数/时长均按母体原样）
# --------------------------------------------------------------------------
_POS_THROW2 = ((199, 32), (114, -1), (22, 30), (0, 46), (100, -1), (195, 29))
_POS_TUO = ((16, 47), (16, 43), (16, 38), (16, 29), (16, 30), (16, 20),
            (16, 15), (16, 15), (16, 15), (16, 15), (16, 30), (16, 29),
            (16, 38), (16, 43), (16, 47), (16, 47))
_POS_BOXING = ((6, 25), (12, 20), (17, 13), (21, 8), (27, 4), (32, 7),
               (37, 12), (41, 17), (42, 19), (34, 13), (25, 8), (17, 5),
               (11, 5), (7, 10), (6, 18), (5, 23))
_POS_HIT = ((161, 121), (173, 124), (208, 166))
_SIZE_HIT = ((75, 75), (68, 68), (52, 52))
_POS_KICK = ((58, 137), (57, 118), (56, 100), (53, 114), (51, 127), (49, 140),
             (48, 113), (48, 86), (48, 58), (49, 98), (51, 137), (52, 177),
             (53, 170), (56, 182), (59, 154))
_POS_EROTIC = ((14, 36), (-12, 18), (38, 28), (4, 9), (50, 42), (18, 1),
               (-4, 3), (51, 20), (2, 26), (44, 40), (12, 5), (50, 30),
               (3, 35), (53, 2), (8, 23), (8, 22), (57, 12), (-3, 13),
               (-8, 7), (-14, 28), (41, 43), (26, 9))
_POS_ESCAPE = ((112, 95), (112, 95), (93, 87), (82, 67), (82, 76),
               (85, 75), (85, 75), (85, 75))
_SIZE_ESCAPE = ((86, 86), (86, 86), (100, 100), (104, 104),
                (103, 103), (103, 103), (103, 103), (103, 103))
_POS_TOUCH_HEAD = ((50, 50), (52, 50), (54, 50), (56, 50), (58, 50))
_SIZE_TOUCH_HEAD = ((80, 80), (70, 75), (60, 70), (50, 65), (80, 80))
_POS_INHALE = ((65, 88), (61, 89), (60, 112), (70, 142), (68, 151), (70, 129),
               (73, 141), (69, 145), (70, 154), (68, 119), (64, 115), (64, 99))
_SIZE_INHALE = ((162, 151), (167, 146), (165, 120), (151, 90), (151, 84),
                (149, 109), (145, 94), (151, 89), (149, 76), (152, 118),
                (160, 121), (161, 140))
_POS_SNUGGLE = ((77, 257), (82, 271), (82, 271), (81, 261), (64, 243))
_SIZE_SNUGGLE = ((174, 183), (175, 169), (175, 169), (175, 178), (194, 193))
_POS_BOUNCE = ((103, 51), (103, 46), (101, 10), (101, 27), (103, 46))
_SIZE_BOUNCE = ((35, 35), (35, 35), (39, 35), (38, 37), (35, 35))


def _swallow_ops():
    out = []
    for n in range(1, 32):
        if n <= 5:
            size, pos = (82, 82), (0, 174)
        elif n == 6:
            size, pos = (82, 83), (12, 160)
        elif n == 7:
            size, pos = (81, 83), (19, 152)
        elif n == 8:
            size, pos = (81, 83), (23, 148)
        elif n == 9:
            size, pos = (81, 83), (26, 145)
        elif n == 10:
            size, pos = (80, 83), (32, 140)
        elif n == 11:
            size, pos = (82, 83), (37, 136)
        elif n == 12:
            size, pos = (81, 84), (42, 131)
        elif n == 13:
            size, pos = (82, 83), (49, 127)
        elif n == 14:
            size, pos = (82, 82), (70, 126)
        elif n == 15:
            size, pos = (79, 80), (88, 128)
        elif n == 16:
            size, pos = (80, 79), (-30, 210)
        elif n == 17:
            size, pos = (76, 77), (-19, 207)
        elif n == 18:
            size, pos = (74, 75), (-14, 200)
        elif n == 19:
            size, pos = (81, 82), (-10, 188)
        elif n == 20:
            size, pos = (82, 84), (-7, 179)
        elif n == 21:
            size, pos = (81, 83), (-3, 170)
        elif n == 22:
            size, pos = (82, 82), (-3, 175)
        elif n == 23:
            size, pos = (82, 82), (-1, 174)
        else:
            size, pos = (82, 82), (0, 174)
        out.append(_same(_op(size, pos)))
    return tuple(out)


_PLAY_POS = (
    (180, 60, 100, 100), (184, 75, 100, 100), (183, 98, 100, 100),
    (179, 118, 110, 100), (156, 194, 150, 48), (178, 136, 122, 69),
    (175, 66, 122, 85), (170, 42, 130, 96), (175, 34, 118, 95),
    (179, 35, 110, 93), (180, 54, 102, 93), (183, 58, 97, 92),
    (174, 35, 120, 94), (179, 35, 109, 93), (181, 54, 101, 92),
    (182, 59, 98, 92), (183, 71, 90, 96), (180, 131, 92, 101),
)
_PLAY_SEQ = (tuple(range(12)) * 2 + tuple(range(8))
             + tuple(range(12, 18)) + tuple(range(18, 23)))

_KISS_SELF = (
    (92, 64), (135, 40), (84, 105), (80, 110), (155, 82), (60, 96),
    (50, 80), (98, 55), (35, 65), (38, 100), (70, 80), (84, 65), (75, 65),
)
_KISS_USER = (
    (58, 90), (62, 95), (42, 100), (50, 100), (56, 100), (18, 120),
    (28, 110), (54, 100), (46, 100), (60, 100), (35, 115), (20, 120),
    (40, 96),
)
_RUB_SELF = (
    (102, 95, 70, 80), (108, 60, 50, 100), (97, 18, 65, 95),
    (65, 5, 75, 75), (95, 57, 100, 55), (109, 107, 65, 75),
)
_RUB_USER = (
    (39, 91), (49, 101), (67, 98), (55, 86), (61, 109), (65, 101),
)


def _play_output():
    frames = _petpet_frames("play", 23)
    ops = _box_ops(_PLAY_POS)
    return OutputSpec(tuple(frames[i] for i in _PLAY_SEQ),
                      tuple(ops[i] if i < len(ops) else () for i in _PLAY_SEQ),
                      "white", "gif", 60)


SPECS = {
    "丢": CommandSpec((300, 300), True, (
        OutputSpec((_asset("丢.jpg"),), (_op((100, 100), (30, 200)),),
                   "direct", "jpg", frame_resize=(512, 512)),
        OutputSpec(_frames("throw", "throw_", 8, "png"), _per(
            _op((34, 34), (108, 35)),
            _op((34, 34), (122, 34)),
            _op((19, 19), (143, 41)),
            _op((126, 126), (17, 128)),
            (_op((190, 190), (-53, 199)), _op((39, 39), (287, 67))),
            _op((37, 37), (276, 69)),
            _op((38, 38), (258, 30)),
            _op((180, 180), (-53, 219)),
        ), "direct", "gif", 100),
        OutputSpec(_frames("throw-2", "throw_", 6, "png"),
                   tuple(_same(_op((84, 84), p)) for p in _POS_THROW2),
                   "direct", "gif", 100),
    )),
    "托": CommandSpec((38, 38), True, (
        OutputSpec(_frames("tuo", "image", 16, "png"),
                   tuple(_same(_op((38, 38), p)) for p in _POS_TUO),
                   "direct", "gif", 100),
    )),
    "吃瓜": CommandSpec((320, 320), True, (
        OutputSpec((_asset("eat.jpg"),), (_op((320, 320), (340, 240)),),
                   "direct", "jpg"),
    )),
    "仰望大佬": CommandSpec((100, 100), True, (
        OutputSpec((_asset("仰望大佬.jpg"),),
                   (_op((100, 100), (395, 460)), _op((100, 100), (606, 442))),
                   "direct", "jpg", frame_resize=(1080, 1080)),
    )),
    "打拳": CommandSpec((73, 73), True, (
        OutputSpec(_frames("boxing", "boxing_", 16, "png"),
                   tuple(_same(_op((73, 73), p)) for p in _POS_BOXING),
                   "white", "gif", 40),
    )),
    "打": CommandSpec((300, 300), True, (
        OutputSpec(_frames("hit", "hit_", 3, "png"),
                   tuple(_same(_op(_SIZE_HIT[i], _POS_HIT[i]))
                         for i in range(3)),
                   "direct", "gif", 100),
        OutputSpec(_frames("hit-2", "hit_", 6, "png"),
                   tuple(_same(_op((27, 27), (66, 58) if i % 2 == 0 else (72, 62)))
                         for i in range(6)),
                   "direct", "gif", 100),
    )),
    "摸头": CommandSpec((30, 30), True, (
        OutputSpec(_frames("touchHead", "touchHead_", 5, "bmp"),
                   tuple(_same(_op(_SIZE_TOUCH_HEAD[i], _POS_TOUCH_HEAD[i]))
                         for i in range(5)),
                   "white", "gif", 60, canvas_size=(160, 160)),
    )),
    "摸鱼": CommandSpec((287, 287), True, (
        OutputSpec((_asset("摸鱼.png"),), (_op((287, 287), (14, 11)),),
                   "white", "png"),
        OutputSpec(_frames("touchFish", "touchFish_", 6, "png"),
                   (_op((144, 144), (78, 77)),), "white", "gif", 130),
    )),
    "摸": CommandSpec((30, 30), True, (
        OutputSpec(_frames("touch", "touch_", 4, "png"),
                   (_op((30, 30), (11, 45)),), "white", "gif", 60),
    )),
    "敲": CommandSpec((75, 75), True, (
        OutputSpec(_frames("knock", "knock_", 2, "png"), _per(
            _op((75, 75), (25, 95)),
            _op((70, 70), (25, 95)),
        ), "direct", "gif", 80),
        OutputSpec(_frames("knock-2", "knock_", 3, "png"),
                   (_op((25, 25), (63, 57)),), "direct", "gif", 200),
    )),
    "赞": CommandSpec((70, 70), True, (
        OutputSpec(_frames("praise", "praise_", 6, "png"), _per(
            None, None, None,
            _op((70, 70), (200, 10)),
            _op((70, 70), (200, 10)),
            _op((70, 70), (200, 10)),
        ), "direct", "gif", 200),
    )),
    "旋转": CommandSpec((146, 146), True, (
        OutputSpec(_frames("whirl", "whirl_", 30, "png"),
                   lambda i: (_op((146, 146), (43, 17), -12 * i),),
                   "direct", "gif", 50),
    )),
    "吃": CommandSpec((290, 290), True, (
        OutputSpec((_asset("eat.png"),), (_op((290, 290), (86, 155)),),
                   "white", "png"),
        OutputSpec((_asset("eat-2.jpg"),), (_op((158, 152), (179, 172)),),
                   "direct", "jpg"),
    )),
    "吞": CommandSpec((300, 300), True, (
        OutputSpec(_frames("swallow", "swallow_", 31, "png"),
                   _swallow_ops(), "white", "gif", 50),
    )),
    "咬": CommandSpec((96, 97), True, (
        OutputSpec(_frames("bite", "bite_", 2, "png"), _per(
            _op((98, 101), (108, 234)),
            _op((96, 100), (108, 237)),
        ), "white", "gif", 100),
    )),
    "快逃": CommandSpec((100, 100), True, (
        OutputSpec(_frames("escape", "escape_", 8, "png"),
                   tuple(_same(_op(_SIZE_ESCAPE[i], _POS_ESCAPE[i]))
                         for i in range(8)),
                   "white", "gif", 150),
    )),
    "色色": CommandSpec((103, 103), True, (
        OutputSpec(_frames("erotic", "erotic_", 22, "png"),
                   tuple(_same(_op((103, 103), p)) for p in _POS_EROTIC),
                   "white", "gif", 100),
    )),
    "舔": CommandSpec((44, 44), True, (
        OutputSpec(_frames("lick", "lick_", 2, "png"),
                   (_op((44, 44), (10, 138)),), "direct", "gif", 100),
    )),
    "拍": CommandSpec((29, 29), True, (
        OutputSpec(_frames("pat", "pat_", 2, "png"), _per(
            _op((29, 29), (2, 45)),
            _op((29, 29), (2, 65)),
        ), "direct", "gif", 100),
    )),
    "鼓掌": CommandSpec((110, 110), True, (
        OutputSpec(_frames("pai", "pai_", 10, "png"),
                   (_op((110, 110), (25, 15)),), "direct", "gif", 100),
    )),
    "爬": CommandSpec((83, 83), True, (
        OutputSpec(_dir_frames("爬"), (_op((83, 83), (0, 415)),),
                   "direct", "jpg", frame_resize=(500, 500), pick_random=True),
    )),
    "推": CommandSpec((279, 279), True, (
        OutputSpec(_frames("push", "push_", 16, "png"),
                   lambda i: (_op((279, 279), (384, 152), -22.5 * i),),
                   "direct", "gif", 100),
    )),
    "踢": CommandSpec((74, 74), True, (
        OutputSpec(_frames("kick", "kick_", 15, "png"),
                   lambda i: (_op((74, 74), _POS_KICK[i], -24 * i),),
                   "direct", "gif", 100),
    )),
    "捂脸": CommandSpec((419, 419), True, (
        OutputSpec((_asset("捂脸.png"),), (_op((419, 419), (46, 0)),),
                   "white", "png"),
    )),
    "踩": CommandSpec((300, 300), True, (
        OutputSpec(_frames("tread", "tread_", 5, "png"), _per(
            _op((103, 65), (31, 188), -26, True),
            _op((103, 65), (31, 188), -26, True),
            _op((90, 71), (51, 209), -14, False),
            _op((85, 76), (52, 203), -7, False),
            _op((88, 82), (49, 198), -7, False),
        ), "white", "gif", 70),
    )),
    "脆弱": CommandSpec((73, 73), True, (
        OutputSpec((_asset("脆弱.png"),), (_op((73, 73), (45, 62)),),
                   "white", "png"),
    )),
    "吸": CommandSpec((300, 300), True, (
        OutputSpec(_frames("inhale", "inhale_", 12, "png"),
                   tuple(_same(_op(_SIZE_INHALE[i], _POS_INHALE[i]))
                         for i in range(12)),
                   "white", "gif", 60),
    )),
    "好玩": CommandSpec((90, 90), True, (
        OutputSpec((_asset("interesting.png"),), (_op((90, 90), (321, 172)),),
                   "white", "png"),
    )),
    "贴贴": CommandSpec((300, 300), True, (
        OutputSpec(_frames("snuggle", "snuggle_", 5, "png"),
                   tuple(_same(_op(_SIZE_SNUGGLE[i], _POS_SNUGGLE[i]))
                         for i in range(5)),
                   "white", "gif", 110),
    )),
    "弹": CommandSpec((100, 100), True, (
        OutputSpec(_frames("bounce", "bounce_", 5, "png"),
                   tuple(_same(_op(_SIZE_BOUNCE[i], _POS_BOUNCE[i]))
                         for i in range(5)),
                   "white", "gif", 70),
    )),
    "致电": CommandSpec((90, 90), True, (
        OutputSpec((_asset("call.jpg"),), (_op((90, 90), (156, 50)),),
                   "direct", "jpg"),
    )),
    "需要": CommandSpec((113, 113), False, (
        OutputSpec((_asset("need.png"),), (_op((113, 113), (328, 232)),),
                   "white", "png"),
    )),
    "扭": CommandSpec((33, 32), True, (
        OutputSpec(_frames("twist", "twist_", 5, "png"),
                   (_op((33, 32), (12, 3)),), "white_top", "gif", 40),
    )),
    "看到": CommandSpec((176, 176), True, (
        OutputSpec((_asset("sight.jpg"),), (_op((176, 176), (610, 160)),),
                   "direct", "jpg"),
    )),
    # ---- Petpet 模板扩充（2026-11-02，素材来自 Dituon/petpet-templates）----
    "讲课": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("teach", 1),
                   _box_ops([[313, 60, 550, 395]], 1), "white", "jpg"),
    )),
    "警察": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("police", 1),
                   _box_ops([[224, 46, 245, 245]], 1), "white", "jpg"),
    )),
    "寻狗启事": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("lost_notice", 1),
                   _box_ops([[182, 109, 353, 353]], 1), "white", "jpg"),
    )),
    "恐龙": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("dinosaur", 1),
                   _box_ops([[88, 110, 204, 173]], 1), "white", "jpg"),
    )),
    "采访": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("interview", 1),
                   _box_ops([[67, 35, 125, 128]], 1), "white_top", "jpg"),
    )),
    "举高高": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("lift", 1),
                   _box_ops([[246, 61, 457, 457]], 1), "white", "jpg"),
    )),
    "玩": CommandSpec((600, 600), False, (_play_output(),)),
    "啃": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("bite", 16), _box_ops([
            [90, 90, 105, 150], [90, 83, 96, 172], [90, 90, 106, 148],
            [88, 88, 97, 167], [90, 85, 89, 179], [90, 90, 106, 151],
            [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
            [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
            [0, 0, 0, 0], [0, 0, 0, 0],
        ], 16), "white", "gif", 50),
    )),
    "挠头": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("scratch_head", 6), _box_ops([
            [4, 5, 53, 46], [7, 6, 50, 45], [6, 8, 50, 42],
            [7, 7, 50, 44], [4, 8, 53, 42], [7, 7, 52, 45],
        ], 6), "white", "gif", 50),
    )),
    "抱": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("twist", 5), _box_ops([
            [25, 66, 80, 80], [25, 66, 80, 80], [23, 68, 80, 80],
            [20, 69, 80, 80], [22, 68, 80, 80],
        ], 5), "white", "gif", 50),
    )),
    "踢球": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("kick_ball", 15), _box_ops([
            [57, 136, 78, 78], [56, 117, 78, 78], [55, 99, 78, 78],
            [52, 113, 78, 78], [50, 126, 78, 78], [48, 139, 78, 78],
            [47, 112, 78, 78], [47, 85, 78, 78], [47, 57, 78, 78],
            [48, 97, 78, 78], [50, 136, 78, 78], [51, 176, 78, 78],
            [52, 169, 78, 78], [55, 181, 78, 78], [58, 153, 78, 78],
        ], 15), "white", "gif", 50),
    )),
    "垃圾": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("garbage", 25), _box_ops([
            [0, 0, 0, 0], [39, 40, 79, 79], [39, 40, 79, 79],
            [39, 30, 79, 79], [39, 30, 79, 79], [39, 32, 79, 79],
            [39, 32, 79, 79], [39, 32, 79, 79], [39, 32, 79, 79],
            [39, 32, 79, 79], [39, 32, 79, 79], [39, 32, 79, 79],
            [39, 32, 79, 79], [39, 32, 79, 79], [39, 32, 79, 79],
            [39, 30, 79, 79], [39, 27, 79, 79], [39, 32, 79, 79],
            [39, 40, 79, 79], [37, 49, 79, 79], [37, 64, 79, 79],
            [37, 67, 79, 79], [39, 69, 79, 79], [37, 70, 79, 79],
            [37, 70, 79, 79],
        ], 25), "white", "gif", 50),
    )),
    "大锤": CommandSpec((600, 600), True, (
        OutputSpec(_petpet_frames("hammer", 7), _box_ops([
            [62, 143, 158, 113], [52, 177, 173, 105], [42, 192, 192, 92],
            [46, 182, 184, 100], [54, 169, 174, 110], [69, 128, 144, 135],
            [65, 130, 152, 124],
        ], 7), "white", "gif", 50),
    )),
    "么么": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("jiujiu", 7),
                   _box_ops([[31, 0, 49, 49]] * 7, 7), "white", "gif", 50),
    )),
    "唱片": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("record", 8),
                   _box_ops([[99, 97, 218, 218]] * 8, 8), "white", "gif", 50),
    )),
    # ---- 下一批：双头像 / 坐标盒旋转 / 静态叠图 ----
    "亲": CommandSpec((300, 300), True, (
        OutputSpec(_petpet_frames("kiss", 13),
                   tuple((_op((50, 50), user, avatar=1),
                          _op((40, 40), self_))
                         for self_, user in zip(_KISS_SELF, _KISS_USER)),
                   "direct", "gif", 50),
    ), second_size=(300, 300), second_clip=True),
    "蹭蹭": CommandSpec((300, 300), True, (
        OutputSpec(_petpet_frames("rub", 6),
                   tuple((_op((75, 75), user, avatar=1),
                          _op((w, h), (x, y)))
                         for (x, y, w, h), user
                         in zip(_RUB_SELF, _RUB_USER)),
                   "direct", "gif", 50),
    ), second_size=(300, 300), second_clip=True),
    "精神支柱": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("support", 1),
                   (_op((274, 274), (-65, 97),
                        box_angle=337, box_origin="DEFAULT"),),
                   "white", "jpg"),
    )),
    "举牌": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("hold", 1),
                   (_op((226, 132), (94, 13),
                        box_angle=9, box_origin="DEFAULT"),),
                   "white", "jpg"),
    )),
    "一直": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("always", 1),
                   (_op((242, 242), (39, 19)),
                    _op((66, 66), (184, 265))),
                   "white_top", "jpg"),
    )),
    "加载中": CommandSpec((600, 600), False, (
        OutputSpec(_petpet_frames("loading", 1),
                   (_op((161, 161), (0, 0)),), "white", "jpg"),
    )),
}

HELP_SECTIONS = [
    ("互动", [
        ("丢 @某人", "丢出去（3 种）"),
        ("托 @某人", "托起来晃"),
        ("摸头 @某人", "摸头"),
        ("摸鱼 @某人", "摸鱼（静图+动图）"),
        ("摸 @某人", "摸一摸"),
        ("拍 @某人", "拍拍"),
        ("舔 @某人", "舔一下"),
        ("踩 @某人", "踩一脚"),
        ("踢 @某人", "踢飞"),
        ("打 @某人", "打一拳（2 种）"),
        ("打拳 @某人", "疯狂打拳"),
        ("敲 @某人", "敲脑袋（2 种）"),
        ("推 @某人", "推走"),
        ("旋转 @某人", "转圈圈"),
        ("弹 @某人", "弹一下"),
        ("扭 @某人", "扭一扭"),
        ("赞 @某人", "点赞"),
        ("玩 @某人", "顶来顶去"),
        ("啃 @某人", "啃一口"),
        ("挠头 @某人", "挠挠头"),
        ("抱 @某人", "抱抱"),
        ("踢球 @某人", "把 TA 当球踢"),
        ("举高高 @某人", "把 TA 举起来"),
        ("采访 @某人", "接受采访"),
        ("亲 @某人", "你亲 TA（双头像）"),
        ("蹭蹭 @某人", "蹭一蹭（双头像）"),
        ("举牌 @某人", "举牌应援"),
    ]),
    ("整活", [
        ("吃 @某人", "吃掉（2 种）"),
        ("吃瓜 @某人", "吃瓜围观"),
        ("吞 @某人", "一口吞"),
        ("咬 @某人", "咬一口"),
        ("色色 @某人", "举牌「色色」"),
        ("脆弱 @某人", "脆弱"),
        ("吸 @某人", "吸一口"),
        ("好玩 @某人", "好玩"),
        ("贴贴 @某人", "贴贴"),
        ("快逃 @某人", "快逃"),
        ("捂脸 @某人", "捂脸"),
        ("需要 @某人", "需要你"),
        ("致电 @某人", "打电话"),
        ("看到 @某人", "看到了"),
        ("仰望大佬 @某人", "仰望大佬"),
        ("爬 @某人", "爬（随机图）"),
        ("鼓掌 @某人", "鼓掌"),
        ("讲课 @某人", "上讲台讲课"),
        ("警察 @某人", "警察局档案照"),
        ("寻狗启事 @某人", "贴一张寻狗启事"),
        ("恐龙 @某人", "被恐龙吃掉"),
        ("垃圾 @某人", "垃圾桶探头"),
        ("大锤 @某人", "吃我一锤"),
        ("么么 @某人", "么么哒"),
        ("唱片 @某人", "黑胶唱片"),
        ("精神支柱 @某人", "精神支柱"),
        ("一直 @某人", "要我一直吗"),
        ("加载中 @某人", "加载中 0%"),
    ]),
    ("用法", [
        ("摸头 @某人", "群里裸指令必须 @ 一个人"),
        ("梗图.摸头", "不 @ 时用自己的头像"),
        ("梗图.丢.2", "多结果模板选第 2 张"),
        ("梗图.帮助 / 梗图.列表", "带预览的子菜单 / 文字清单"),
    ]),
]


def command_menu():
    return {"title": "梗图指令",
            "sections": [{"section": name,
                          "items": [{"cmd": c, "desc": d} for c, d in items]}
                         for name, items in HELP_SECTIONS]}


def _alias_text():
    groups = {}
    for alias, command in ALIASES.items():
        groups.setdefault(command, []).append(alias)
    return "、".join("%s=%s" % ("/".join(names), command)
                    for command, names in groups.items())


def list_text():
    lines = ["可用模板（%d 个）：" % len(SPECS)]
    for name, items in HELP_SECTIONS[:2]:
        lines.append("%s：%s" % (name, "、".join(c.split(" ")[0] for c, _ in items)))
    lines.append("别名：" + _alias_text())
    lines.append("")
    lines.append("用法：")
    lines.append("  群里：摸头 @某人 / 丢.2 @某人")
    lines.append("  自用：梗图.摸头 / 梗图.丢.2")
    lines.append("  双头像：亲/蹭蹭 → 你 + @对象；不 @ 时两边都用自己")
    lines.append("  序号从 1 开始；多结果：丢3 打2 敲2 摸鱼2 吃2")
    lines.append("  发「梗图.帮助」看带预览的子菜单")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
def _normalize(text):
    s = str(text or "").strip()
    for a, b in (("．", "."), ("。", "."), ("：", ":"), ("，", ","), ("　", " ")):
        s = s.replace(a, b)
    return s


def extract_text_and_at(data, raw_message):
    """从 OneBot 消息段取文本与最后一个有效 @；兼容字符串/CQ 码上报。"""
    texts = []
    at_qq = None
    segments = (data or {}).get("message")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            kind = seg.get("type")
            payload = seg.get("data") or {}
            if kind == "text":
                texts.append(str(payload.get("text") or ""))
            elif kind == "at":
                qq = str(payload.get("qq") or "")
                if qq.isdigit() and int(qq) > 0:
                    at_qq = int(qq)
    text = "".join(texts).strip()
    if not text:
        text = str(raw_message or "").strip()
    if at_qq is None:
        match = (re.search(r"\[CQ:at,qq=(\d+)\]", text)
                 or re.search(r"\[@(\d+)\]", text))
        if match:
            at_qq = int(match.group(1))
    text = re.sub(r"\[CQ:at,qq=\d+\]", "", text)
    text = re.sub(r"\[@\d+\]", "", text)
    return text.strip(), at_qq


def parse(text, at_qq=None, sender_qq=None, is_group=True):
    raw = text
    s = _normalize(text)
    if not s:
        return MemeReq(raw=raw)

    explicit = False
    if s == PREFIX:
        return MemeReq(action="help", explicit=True, raw=raw, ok=True)
    if s.startswith(PREFIX):
        rest = s[len(PREFIX):]
        if rest[:1] in _SEP:
            rest = rest.lstrip(_SEP)
            explicit = True
        elif rest in _SUB:
            explicit = True
        else:
            return MemeReq(raw=raw)
    else:
        rest = s

    if not explicit and not at_qq:
        return MemeReq(raw=raw)

    if rest in _SUB:
        return MemeReq(action=_SUB[rest], explicit=explicit, raw=raw, ok=True)

    tokens = [t for t in re.split(r"[.,\s]+", rest) if t]
    if not tokens:
        return MemeReq(action="help", explicit=explicit, raw=raw, ok=True) \
            if explicit else MemeReq(raw=raw)

    command = tokens[0].strip("！!～~。. ")
    command = ALIASES.get(command, command)
    if command not in SPECS:
        if explicit:
            return MemeReq(action="error", explicit=True, raw=raw,
                           error="没认出模板「%s」" % tokens[0].strip("！!～~。. "))
        return MemeReq(raw=raw)

    index = 0
    target = at_qq
    for token in tokens[1:]:
        if token.startswith("@") and token[1:].isdigit():
            target = int(token[1:])
        elif token.isdigit():
            index = max(0, int(token) - 1)
        else:
            if explicit:
                return MemeReq(action="error", explicit=True, raw=raw,
                               error="多出来的参数「%s」" % token)
            return MemeReq(raw=raw)

    spec = SPECS[command]
    if spec.second_size:
        other = target or sender_qq
        self_qq = sender_qq or other
        if not self_qq or not other:
            return MemeReq(action="error", explicit=explicit, raw=raw,
                           error="需要发送者和 @ 对象")
        return MemeReq(action="make", command=command, index=index,
                       target_qq=int(self_qq), target2_qq=int(other),
                       explicit=explicit, raw=raw, ok=True)
    if not target:
        target = sender_qq
    if not target:
        return MemeReq(action="error", explicit=explicit, raw=raw,
                       error="需要 @ 一个对象")
    return MemeReq(action="make", command=command, index=index,
                   target_qq=int(target), explicit=explicit, raw=raw, ok=True)


# --------------------------------------------------------------------------
# 头像
# --------------------------------------------------------------------------
_avatar_lock = threading.Lock()


def _fetch_avatar(qq, size, clip):
    try:
        qq = int(qq)
    except (TypeError, ValueError):
        return None
    if qq <= 0:
        return None
    os.makedirs(AVATAR_DIR, exist_ok=True)
    cache = os.path.join(AVATAR_DIR, "%d.jpg" % qq)
    fresh = (os.path.exists(cache)
             and time.time() - os.path.getmtime(cache) < AVATAR_TTL_SEC)
    if not fresh:
        with _avatar_lock:
            fresh = (os.path.exists(cache)
                     and time.time() - os.path.getmtime(cache) < AVATAR_TTL_SEC)
            if not fresh:
                try:
                    resp = requests.get(AVATAR_URL.format(qq), timeout=(3, 10),
                                        headers={"User-Agent": AVATAR_UA})
                    if resp.status_code == 200 and len(resp.content) > 1024:
                        tmp = cache + ".part"
                        with open(tmp, "wb") as handle:
                            handle.write(resp.content)
                        with Image.open(tmp) as probe:
                            probe.verify()
                        os.replace(tmp, cache)
                except Exception:
                    pass
    if not os.path.exists(cache):
        return None
    try:
        with Image.open(cache) as image:
            avatar = image.convert("RGBA").resize(size)
    except Exception:
        return None
    if clip:
        mask = Image.new("L", avatar.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, avatar.size[0], avatar.size[1]),
                                     fill=255)
        avatar.putalpha(mask)
    return avatar


# --------------------------------------------------------------------------
# 绘制
# --------------------------------------------------------------------------
_cleanup_lock = threading.Lock()
_last_cleanup = 0.0


def _cleanup_results():
    global _last_cleanup
    now = time.time()
    with _cleanup_lock:
        if now - _last_cleanup < 86400:
            return
        _last_cleanup = now
    cutoff = now - RESULT_KEEP_DAYS * 86400
    try:
        for name in os.listdir(OUTPUT_DIR):
            if name == "avatar":
                continue
            path = os.path.join(OUTPUT_DIR, name)
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError:
        pass


def _ops_for_frame(ops, index):
    if callable(ops):
        return ops(index)
    if not isinstance(ops, tuple) or not ops:
        return ()
    if isinstance(ops[0], AvatarReq):
        return ops
    return ops[index]


def _rotate_box(image, angle, origin):
    """按 Petpet 的坐标盒语义旋转：围绕盒左上角或中心，保留完整旋转内容。"""
    width, height = image.size
    if not angle:
        return image, (0, 0)
    rotated = image.rotate(-angle, expand=True)
    if origin == "CENTER":
        return rotated, ((rotated.width - width) / 2.0,
                         (rotated.height - height) / 2.0)
    theta = math.radians(angle)
    vx, vy = -width / 2.0, -height / 2.0
    dx = vx * math.cos(theta) - vy * math.sin(theta)
    dy = vx * math.sin(theta) + vy * math.cos(theta)
    return rotated, (-(rotated.width / 2.0 + dx),
                     -(rotated.height / 2.0 + dy))


def _paste_ops(base, avatars, ops):
    for item in ops:
        avatar = avatars[min(max(item.avatar, 0), len(avatars) - 1)]
        if item.box_angle:
            image, offset = _rotate_box(avatar.resize(item.size),
                                        item.box_angle, item.box_origin)
            base.paste(image, (int(round(item.pos[0] + offset[0])),
                               int(round(item.pos[1] + offset[1]))), image)
            continue
        image = avatar.resize(item.size)
        if item.angle:
            image = image.rotate(item.angle, expand=item.expand)
        base.paste(image, item.pos, image.split()[3])


def _compose(frame_path, output, avatars, frame_index):
    with Image.open(frame_path) as source:
        if output.mode == "direct" and source.mode in ("RGB", "RGBA"):
            frame = source.copy()
        else:
            frame = source.convert("RGBA")
    if output.frame_resize:
        frame = frame.resize(output.frame_resize)
    ops = _ops_for_frame(output.ops, frame_index)
    if output.mode == "white":
        base = Image.new("RGBA", output.canvas_size or frame.size,
                         (255, 255, 255, 255))
        _paste_ops(base, avatars, ops)
        base.paste(frame, (0, 0), frame.split()[3])
    elif output.mode == "white_top":
        base = Image.new("RGBA", output.canvas_size or frame.size,
                         (255, 255, 255, 255))
        base.paste(frame, (0, 0), frame.split()[3])
        _paste_ops(base, avatars, ops)
    else:
        base = frame
        _paste_ops(base, avatars, ops)
    return base


def _save(images, output):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    name = "meme_%d_%s.%s" % (int(time.time() * 1000),
                              uuid.uuid4().hex[:8], output.ext)
    path = os.path.join(OUTPUT_DIR, name)
    tmp = path + ".part"
    try:
        if output.ext == "gif":
            images[0].save(tmp, format="GIF", append_images=images[1:],
                           save_all=True, duration=output.duration, loop=0)
        elif output.ext in ("jpg", "jpeg"):
            image = images[0]
            if image.mode != "RGB":
                canvas = Image.new("RGB", image.size, (255, 255, 255))
                canvas.paste(image, (0, 0), image.split()[3]
                             if image.mode == "RGBA" else None)
                image = canvas
            image.save(tmp, format="JPEG")
        else:
            images[0].save(tmp, format="PNG")
        os.replace(tmp, path)
        return path
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def render(req):
    """生成指定结果。返回 (本地路径, 该模板结果总数)；头像失败返回 (None, 总数)。"""
    spec = SPECS[req.command]
    total = len(spec.outputs)
    selected = min(max(int(req.index or 0), 0), total - 1)
    avatars = [_fetch_avatar(req.target_qq, spec.avatar_size, spec.clip)]
    if spec.second_size:
        avatars.append(_fetch_avatar(req.target2_qq or req.target_qq,
                                     spec.second_size, spec.second_clip))
    if any(avatar is None for avatar in avatars):
        return None, total
    output = spec.outputs[selected]
    frames = output.frames
    if output.pick_random:
        frames = (random.choice(frames),)
    images = [_compose(path, output, avatars, i)
              for i, path in enumerate(frames)]
    _cleanup_results()
    return _save(images, output), total


# --------------------------------------------------------------------------
# 子菜单预览图（借鉴 meme-generator 的表情列表图）
# --------------------------------------------------------------------------
GRID_WIDTH = 640
GRID_COLS = 4
GRID_TILE = 96
GRID_CELL_H = 160
GRID_PAD = 24
GRID_GAP = 10


def _preview_avatar(size=300, color=(92, 98, 112)):
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, size - 1, size - 1), fill=tuple(color) + (255,))
    draw.ellipse((int(size * 0.32), int(size * 0.20),
                  int(size * 0.68), int(size * 0.56)),
                 fill=(232, 234, 240, 255))
    draw.ellipse((int(size * 0.16), int(size * 0.54),
                  int(size * 0.84), int(size * 1.04)),
                 fill=(232, 234, 240, 255))
    return image


def _fit(image, box):
    width, height = image.size
    scale = min(box / float(width), box / float(height))
    size = (max(1, int(round(width * scale))),
            max(1, int(round(height * scale))))
    return image.resize(size, Image.Resampling.LANCZOS)


def _short_desc(desc, command):
    raw = desc or ""
    match = re.search(r"[（(](.*?)[）)]", raw)
    text = re.sub(r"[（(].*?[）)]", "", raw).replace(" @某人", "").strip()
    if not text or text == command:
        return match.group(1).strip() if match else ""
    return text


def _preview_frame_index(output):
    if output.pick_random:
        return 0
    for index in range(len(output.frames)):
        if _ops_for_frame(output.ops, index):
            return index
    return 0


def _preview_image(command, avatars):
    output = SPECS[command].outputs[0]
    index = _preview_frame_index(output)
    return _compose(output.frames[index], output, avatars, index)


def _grid_path():
    os.makedirs(MENU_DIR, exist_ok=True)
    return os.path.join(MENU_DIR, "templates_%s_%d.png"
                        % (datetime.now().strftime("%Y-%m-%d"), len(SPECS)))


def render_grid():
    """梗图独立子菜单：按互动/整活分组的模板缩略图网格。"""
    path = _grid_path()
    if os.path.exists(path) and os.path.getsize(path) > 1024:
        return path

    from services.menu_render import THEMES, get_font
    theme = THEMES.get("dark") or THEMES["light"]
    groups = HELP_SECTIONS[:2]
    rows = sum((len(items) + GRID_COLS - 1) // GRID_COLS
               for _, items in groups)
    cell_w = (GRID_WIDTH - GRID_PAD * 2
              - GRID_GAP * (GRID_COLS - 1)) // GRID_COLS
    height = 100 + len(groups) * 42 + rows * GRID_CELL_H + 50
    image = Image.new("RGB", (GRID_WIDTH, height), theme["bg"])
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, GRID_WIDTH - 1, height - 1], radius=16,
                           outline=theme["border"], width=3)

    title_font = get_font(30, bold=True)
    subtitle_font = get_font(15)
    section_font = get_font(18, bold=True)
    cmd_font = get_font(16, bold=True)
    desc_font = get_font(12)
    footer_font = get_font(13)

    title = "梗图模板"
    title_w = draw.textlength(title, font=title_font)
    draw.text(((GRID_WIDTH - title_w) / 2, 26), title,
              font=title_font, fill=theme["title"])
    subtitle = "群里：摸头 @某人 · 自用：梗图.摸头"
    subtitle_w = draw.textlength(subtitle, font=subtitle_font)
    draw.text(((GRID_WIDTH - subtitle_w) / 2, 70), subtitle,
              font=subtitle_font, fill=theme["subtitle"])

    avatar_self = _preview_avatar()
    avatar_other = _preview_avatar(color=(196, 108, 62))
    y = 100
    for section, items in groups:
        header_w = draw.textlength(section, font=section_font) + 24
        draw.rounded_rectangle([GRID_PAD, y, GRID_PAD + header_w, y + 32],
                               radius=6, fill=theme["section_fill"])
        draw.text((GRID_PAD + 12, y + 3), section, font=section_font,
                  fill=theme["section_text"])
        y += 42
        for index, (label, desc) in enumerate(items):
            command = label.split(" ")[0]
            col = index % GRID_COLS
            row = index // GRID_COLS
            x = GRID_PAD + col * (cell_w + GRID_GAP)
            top = y + row * GRID_CELL_H
            tile_x = x + (cell_w - GRID_TILE) // 2
            tile_y = top + 4
            draw.rounded_rectangle([tile_x, tile_y,
                                    tile_x + GRID_TILE, tile_y + GRID_TILE],
                                   radius=10, fill=(255, 255, 255))
            thumb = _fit(
                _preview_image(command, (avatar_self, avatar_other))
                .convert("RGBA"), GRID_TILE - 8)
            image.paste(thumb,
                        (tile_x + (GRID_TILE - thumb.width) // 2,
                         tile_y + (GRID_TILE - thumb.height) // 2),
                        thumb)
            cmd_w = draw.textlength(command, font=cmd_font)
            draw.text((x + (cell_w - cmd_w) / 2, tile_y + GRID_TILE + 8),
                      command, font=cmd_font, fill=theme["cmd"])
            short = _short_desc(desc, command)
            if short:
                short_w = draw.textlength(short, font=desc_font)
                draw.text((x + (cell_w - short_w) / 2,
                           tile_y + GRID_TILE + 30),
                          short, font=desc_font, fill=theme["desc"])
        y += ((len(items) + GRID_COLS - 1) // GRID_COLS) * GRID_CELL_H

    footer = ("共 %d 个模板 · 序号从 1 开始 · 梗图.帮助 随时回看"
              % len(SPECS))
    draw.text((GRID_PAD, height - 30), footer, font=footer_font,
              fill=theme["footer"])
    date = datetime.now().strftime("%Y-%m-%d")
    date_w = draw.textlength(date, font=footer_font)
    draw.text((GRID_WIDTH - GRID_PAD - date_w, height - 30), date,
              font=footer_font, fill=theme["footer"])

    tmp = path + ".part"
    try:
        image.save(tmp, format="PNG")
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


# --------------------------------------------------------------------------
# 发送
# --------------------------------------------------------------------------
def _file_url(path):
    path = os.path.abspath(str(path)).replace("\\", "/")
    return path if path.startswith("file://") else "file://" + path


def _send_image(b_s, is_group, target_id, path):
    chain = b_s.message_chain_make_image(_file_url(path))
    if is_group:
        b_s.sendmessage_group(int(target_id), chain)
    else:
        b_s.sendmeassage_friend(int(target_id), chain)


def _reply(b_s, is_group, target_id, text):
    chain = b_s.message_chain_make(text)
    if is_group:
        b_s.sendmessage_group(int(target_id), chain)
    else:
        b_s.sendmeassage_friend(int(target_id), chain)


def _help_text():
    return "\n".join([
        "梗图 · 头像模板",
        "群里：摸头 @某人 / 丢.2 @某人",
        "自用：梗图.摸头 / 梗图.丢.2",
        "双头像：亲/蹭蹭 → 你 + @对象；不 @ 时两边都用自己",
        "别名：" + _alias_text(),
        "序号从 1 开始；多结果：丢3 打2 敲2 摸鱼2 吃2",
        "发「梗图.列表」看文字清单",
    ])


def _make_node(b_s, content):
    try:
        bot_qq = str((b_s.read_data("data/config.json") or {}).get("bot_qq") or "0")
    except Exception:
        bot_qq = "0"
    maker = getattr(b_s, "make_node", None) or getattr(b_s, "forward_node", None)
    return maker("疯鼠", bot_qq, content) if maker else None


def _send_forward(b_s, is_group, target_id, nodes):
    if hasattr(b_s, "send_forward_msg"):
        return b_s.send_forward_msg("group" if is_group else "private",
                                    int(target_id), nodes, source="梗图指令")
    if is_group and hasattr(b_s, "send_group_forward_msg"):
        return b_s.send_group_forward_msg(int(target_id), nodes)
    if not is_group and hasattr(b_s, "sendmessage_friend_zhuanfa"):
        b_s.sendmessage_friend_zhuanfa(
            int(target_id), {"user_id": int(target_id), "messages": nodes})
        return {"status": "ok", "retcode": 0}
    return None


def _forward_ok(resp):
    if not isinstance(resp, dict):
        return False
    if resp.get("status") == "failed":
        return False
    ret = resp.get("retcode")
    return ret is None or ret == 0 or str(ret) == "0"


def _send_help(b_s, is_group, target_id):
    image = None
    try:
        image = render_grid()
    except Exception:
        pass

    if image:
        try:
            text_node = _make_node(b_s, b_s.message_chain_make(_help_text()))
            image_node = _make_node(b_s, b_s.message_chain_make_image(
                _file_url(image)))
            if text_node and image_node:
                resp = _send_forward(b_s, is_group, target_id,
                                     [text_node, image_node])
                if _forward_ok(resp):
                    return
        except Exception:
            pass
        try:
            from services.menu_render import send_menu_image
            from services.menu_summary import random_summary
            send_menu_image(b_s, is_group, target_id, image,
                            summary=random_summary())
            return
        except Exception:
            pass

    try:
        from services.menu_render import render_menu, send_menu_image
        from services.menu_summary import random_summary
        image = render_menu(command_menu(), output_dir=MENU_DIR)
        send_menu_image(b_s, is_group, target_id, image,
                        summary=random_summary())
        return
    except Exception:
        pass
    _reply(b_s, is_group, target_id, list_text())


_render_sem = asyncio.Semaphore(2)


async def submit_meme(b_s, logger, is_group, target_id, raw_message,
                      data=None, sender_id=None):
    """梗图入口。返回 True 表示已认领该消息。"""
    text, at_qq = extract_text_and_at(data, raw_message)
    req = parse(text, at_qq=at_qq, sender_qq=sender_id, is_group=is_group)
    if req.action == "none":
        return False
    if req.action == "help":
        await asyncio.to_thread(_send_help, b_s, is_group, target_id)
        return True
    if req.action == "list":
        await asyncio.to_thread(_reply, b_s, is_group, target_id, list_text())
        return True
    if req.action == "error":
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            (req.error or "没认出这个指令") + "；发「梗图.帮助」看全部。")
        return True

    try:
        async with _render_sem:
            path, total = await asyncio.to_thread(render, req)
    except Exception as e:
        if logger:
            logger.exception("梗图生成失败 | cmd=%s | target=%s"
                             % (req.command, req.target_qq), e)
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id, "梗图生成失败，换个模板试试。")
        return True

    if not path:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id, "没拿到 TA 的头像，稍后再试。")
        return True
    if req.index >= total:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "这个模板只有 %d 张，先给你第 1 张。" % total)
    await asyncio.to_thread(_send_image, b_s, is_group, target_id, path)
    return True
