# -*- coding: utf-8 -*-
"""疯鼠表情包（2026-10-14 新增）。

形象来源：**从现有 ComfyUI 工作流里提取**，不另立一套。
    ComfyUI/user/default/workflows/fengshu_scene_v2.json
      → [CHARACTER] 段 + [QUALITY] 段 + 负向词 + IPAdapter 锚定参数
    参考图：ComfyUI/input/fengshu_sheet_v2_00001_input.png
    底模：waiIllustrious_v130.safetensors，832×1216 / 30 步 / cfg5.5 / dpmpp_2m_sde_gpu + karras

可调参数（用户要求：是否 Q 版 / 是否配文 / 配文位置，默认随机）：
    表情包.<情绪>                全部参数随机
    表情包.Q版.<情绪> / 表情包.正常.<情绪>
    表情包.配文.<情绪> / 表情包.无字.<情绪>
    表情包.上.<情绪> / 表情包.下.<情绪> / 表情包.中.<情绪>
    表情包.文=<自定义文字>.<情绪>
修饰词可任意组合、顺序无关。
"""
import os
import random
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STICKER_DIR = os.path.join(ROOT, "data", "output", "sticker")

# --------------------------------------------------------------------------
# 形象（直接摘自 fengshu_scene_v2.json 的 fixed prompt）
# --------------------------------------------------------------------------
# 2026-10-14 实测补强：只用工作流原句时发梢容易跑成红色、Q 版容易出「贴纸九宫格」，
# 因此把 CHARACTER_BASE.md v1.4 的发色锁（发尾=浅粉）与「单张单角色」一起并进来。
CHARACTER = ("anthropomorphic mouse girl, solo, single character, "
             "big round mouse ears, (white hair:1.4), (light pink hair tips:1.4), "
             "(pink inner hair:1.2), pink gradient tips, pink eyes, "
             "(red hair clip:1.4), hair ornament, "
             "(white hoodie:1.2), hood down, white drawstring, "
             "(white mouse tail:1.2), pale skin")
QUALITY = "flat color, clean lineart, black outline, best quality"

NEGATIVE = ("mouse print, chest print, graphic print, red hair streak, red hair, "
            "yellow skin, blue hair, purple hair, blue skin, purple legs, "
            "colored legs, dark tail, multiple characters, different outfits, "
            "multiple tails, extra fingers, bad hands, bad anatomy, watermark, "
            "text, signature, blurry, lowres, human ears, missing tail, realistic, "
            "photo, 3d render, messy layout")

# 表情包特有的负向：不要整张图、不要复杂构图（表情包要大头贴式）
STICKER_NEG_EXTRA = ("detailed background, scenery, landscape, multiple views, "
                     "character sheet, sticker sheet, grid, collage, 2x2, "
                     "split screen, multiple panels, multiple images, "
                     "speech bubble, frame, border, "
                     "red hair tips, red ends, orange hair, "
                     "crimson hair, dark red hair, red gradient, red highlights, "
                     "black hair clip, green hair clip, blue hair clip")

# 工作流原负向里的 `red hair` 会把「红发卡」一起压没（实测发卡变绿），
# 这里单独摘出来，用 (red hair clip:1.4) 正向锁住即可。
NEGATIVE_OVERRIDE_DROP = ("red hair,",)

# --------------------------------------------------------------------------
# 情绪表：tag + 配文池
# --------------------------------------------------------------------------
EMOTIONS = {
    "开心": ("happy, open mouth smile, laughing, sparkling eyes, bright",
             ["嘿嘿", "开心！", "好耶", "乐了"]),
    "生气": ("angry, pout, frown, furrowed brow, gritted teeth",
             ["气死", "哼！", "不理你了", "别惹我"]),
    "难过": ("sad, crying, tears, drooping ears, downcast eyes",
             ["呜…", "难过", "有点想哭"]),
    "无语": ("expressionless, deadpan, sweatdrop, half-closed eyes",
             ["……", "无语", "你说啥", "？"]),
    "惊讶": ("surprised, wide eyes, open mouth, exclamation, shocked",
             ["诶？！", "惊了", "什么鬼"]),
    "害羞": ("blush, shy, embarrassed, hands on face, looking away",
             ["害羞", "别看了", "嘿嘿嘿"]),
    "得意": ("smug, confident, smirk, arms crossed, proud",
             ["稳了", "就这？", "小意思"]),
    "困": ("sleepy, half-closed eyes, yawning, zzz, drowsy",
           ["困了", "睡觉去", "晚安"]),
    "饿": ("hungry, drooling, staring at food, empty stomach",
           ["饿了", "好想吃", "饭呢"]),
    "破防": ("wailing, streaming tears, sobbing, distressed",
             ["呜呜呜", "破防了", "顶不住"]),
    "骂人": ("angry, shouting, motion lines, gritted teeth, rage",
             ["你过来啊", "生气气", "过分"]),
    "点赞": ("thumbs up, wink, cheerful, approval",
             ["好耶", "冲！", "可以可以"]),
    "摸鱼": ("slacking off, lying down, relaxed, lazy",
             ["摸鱼", "躺平", "先歇会"]),
    "求求": ("pleading, puppy eyes, hands clasped together, begging",
             ["求求了", "拜托", "帮帮我"]),
}

EMOTION_ALIAS = {
    "高兴": "开心", "快乐": "开心", "笑": "开心",
    "愤怒": "生气", "气": "生气",
    "伤心": "难过", "哭": "破防",
    "尴尬": "无语", "问号": "无语",
    "吃惊": "惊讶", "震惊": "惊讶",
    "可爱": "害羞", "羞": "害羞",
    "骄傲": "得意", "装逼": "得意",
    "睡": "困", "困困": "困",
    "饿饿": "饿",
    "怒": "骂人", "凶": "骂人",
    "赞": "点赞", "ok": "点赞", "OK": "点赞", "比心": "点赞",
    "懒": "摸鱼", "摆烂": "摸鱼",
    "求": "求求", "拜托了": "求求",
}

POSITIONS = {"上": "top", "上边": "top", "下": "bottom", "下边": "bottom",
             "中": "middle", "中间": "middle"}


class StickerReq:
    __slots__ = ("ok", "action", "emotion", "q_version", "caption", "caption_text",
                 "position", "model", "error", "raw")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))
        if self.ok is None:
            self.ok = False

    def __repr__(self):
        return ("StickerReq(ok=%r action=%r emotion=%r q=%r cap=%r pos=%r text=%r "
                "err=%r)" % (self.ok, self.action, self.emotion, self.q_version,
                             self.caption, self.position, self.caption_text,
                             self.error))


_PREFIX = ("表情包", "疯鼠表情包", "鼠鼠表情包", "鼠鼠表情", "表情", "疯鼠表情")

_SUB = {
    "帮助": "帮助", "菜单": "帮助", "列表": "列表", "情绪": "列表",
}

_RE_EMOTION = None


def _emotion_re():
    global _RE_EMOTION
    if _RE_EMOTION is None:
        keys = set(EMOTIONS) | set(EMOTION_ALIAS)
        alt = "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))
        _RE_EMOTION = re.compile(r"(" + alt + r")")
    return _RE_EMOTION


def strip_prefix(raw):
    """认领「表情包」指令并返回主体。容忍点号两侧的空格（`表情包 . 开心`）。"""
    m = (raw or "").strip()
    for p in sorted(_PREFIX, key=len, reverse=True):
        if m == p:
            return True, ""
        if m.startswith(p):
            tail = m[len(p):]
            if tail[:1] in (".", "．", " ", "\t", ":", "："):
                return True, tail.lstrip(".．:： \t")
            # 无分隔符也认：`表情包帮助`、`表情包列表`
            for sub in _SUB:
                if tail.startswith(sub):
                    return True, tail
    return False, ""


def parse(raw):
    """解析一条表情包指令。修饰词可任意组合、顺序无关。"""
    is_cmd, rest = strip_prefix(raw)
    if not is_cmd:
        return StickerReq(ok=False, action="none", error="not_a_sticker_command")

    # 自定义配文写成 文=xxx，必须放在整条指令末尾（内容里可能带点号/空格），
    # 先整段摘出来，剩下的部分再按「点号 / 空格 / 逗号」切 token。
    caption_text = None
    mtext = re.search(r"文[=:](.+)$", rest)
    if mtext:
        caption_text = mtext.group(1).strip()
        rest = rest[:mtext.start()]

    tokens = [t for t in re.split(r"[.\s,，]+", rest.replace("，", " ")) if t]
    if len(tokens) == 1 and tokens[0] in _SUB:
        return StickerReq(ok=True, action=_SUB[tokens[0]], raw=raw)
    if not tokens:
        if caption_text:
            return StickerReq(ok=False, action="error",
                              error="文= 需要同时给出情绪，例如 表情包.开心.文=嘿嘿",
                              caption_text=caption_text, raw=raw)
        return StickerReq(ok=True, action="random", raw=raw)

    q_version = None
    caption = None
    position = None
    emotion = None
    model = None
    leftovers = []

    for tok in tokens:
        t = tok.strip(".")
        if t in ("Q版", "q版", "q", "Q", "chibi", "Q图"):
            q_version = True
            continue
        if t in ("正常", "普通", "非Q版"):
            q_version = False
            continue
        if t in ("配文", "带字", "有字"):
            caption = True
            continue
        if t in ("无字", "不配文", "无配文", "纯图"):
            caption = False
            continue
        if t in POSITIONS:
            position = POSITIONS[t]
            continue
        if t.startswith("模型=") or t.startswith("模型:") or t.startswith("模型."):
            model = t[3:].strip()
            continue
        m = _emotion_re().fullmatch(t)
        if m:
            emotion = EMOTION_ALIAS.get(m.group(1), m.group(1))
            continue
        leftovers.append(tok)

    if emotion is None and leftovers:
        # 「表情包.开心一点」这类带后缀的写法：整串里搜一次
        m = _emotion_re().search(" ".join(leftovers))
        if m:
            emotion = EMOTION_ALIAS.get(m.group(1), m.group(1))

    if emotion is None and not leftovers:
        return StickerReq(ok=True, action="random", q_version=q_version,
                          caption=caption, position=position,
                          caption_text=caption_text, model=model, raw=raw)
    if emotion is None:
        return StickerReq(ok=False, action="error", error="不认识这个情绪",
                          caption_text=caption_text, raw=raw)

    if caption_text:
        caption = True
    return StickerReq(ok=True, action="make", emotion=emotion, q_version=q_version,
                      caption=caption, position=position,
                      caption_text=caption_text, model=model, raw=raw)


def resolve_random(req, rng=None):
    """默认参数随机选取。"""
    rng = rng or random
    if req.emotion is None:
        req.emotion = rng.choice(list(EMOTIONS.keys()))
    if req.q_version is None:
        req.q_version = rng.random() < 0.55
    if req.caption is None:
        req.caption = rng.random() < 0.7
    if req.position is None:
        req.position = rng.choice(["bottom", "bottom", "top", "middle"])
    if req.caption and not req.caption_text:
        req.caption_text = rng.choice(EMOTIONS[req.emotion][1])
    return req


def build_prompt(req, extra_quality="", extra_negative=""):
    """拼正/负提示词。Q 版走 chibi 路线。"""
    face = EMOTIONS[req.emotion][0]
    if req.q_version:
        body = ("chibi, super deformed, big head small body, large head, "
                "full body, centered, simple background, white background, sticker")
    else:
        body = ("upper body portrait, big face, close-up, centered, "
                "simple background, white background, sticker")
    pos = ", ".join(x for x in [CHARACTER, face, body, QUALITY, extra_quality] if x)
    base_neg = NEGATIVE
    for drop in NEGATIVE_OVERRIDE_DROP:
        base_neg = base_neg.replace(drop, "")
    neg = ", ".join(x for x in [base_neg, STICKER_NEG_EXTRA, extra_negative] if x)
    return pos, neg, face


# --------------------------------------------------------------------------
# 配文（PIL 直接烧录文字，位置可控）
# --------------------------------------------------------------------------
def render_caption(img_path, text, position="bottom", out_path=None):
    """把配文烧进图片。返回新文件路径；失败返回原路径。"""
    if not text:
        return img_path
    try:
        from PIL import Image, ImageDraw
        from services.menu_render import get_font
    except Exception:
        return img_path
    try:
        img = Image.open(img_path).convert("RGBA")
        w, h = img.size
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)

        # 自动字号：占宽 84%，最多两行
        size = max(20, int(h * 0.16))
        lines = [text]
        while size > 18:
            font = get_font(size, bold=True)
            if draw.textlength(text, font=font) <= w * 0.84:
                break
            size -= 2
        font = get_font(size, bold=True)
        if draw.textlength(text, font=font) > w * 0.84:
            mid = max(1, len(text) // 2)
            lines = [text[:mid], text[mid:]]

        line_h = int(size * 1.25)
        total_h = line_h * len(lines)
        if position == "top":
            y0 = int(h * 0.05)
        elif position == "middle":
            y0 = (h - total_h) // 2
        else:
            y0 = int(h * 0.95) - total_h

        sw = max(2, size // 9)
        for i, line in enumerate(lines):
            tw = draw.textlength(line, font=font)
            draw.text(((w - tw) / 2, y0 + i * line_h), line, font=font,
                      fill=(255, 255, 255, 255), stroke_width=sw,
                      stroke_fill=(0, 0, 0, 255))
        out = Image.alpha_composite(img, layer).convert("RGB")
        if not out_path:
            os.makedirs(STICKER_DIR, exist_ok=True)
            base = os.path.splitext(os.path.basename(img_path))[0]
            out_path = os.path.join(STICKER_DIR, base + "_cap.png")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        out.save(out_path)
        return out_path
    except Exception:
        return img_path


HELP_SECTIONS = [
    ("生成", [
        ("表情包.<情绪>", "随机 Q版/配文/位置"),
        ("表情包.<情绪>.<...>", "修饰词可任意组合"),
        ("表情包", "随机情绪 + 随机参数"),
    ]),
    ("参数", [
        ("表情包.Q版.<情绪> / 表情包.正常.<情绪>", "是否 Q 版"),
        ("表情包.配文.<情绪> / 表情包.无字.<情绪>", "是否配文"),
        ("表情包.上/下/中.<情绪>", "配文位置"),
        ("表情包.文=<自定义文字>.<情绪>", "指定配文内容"),
        ("表情包.模型=<别名>.<情绪>", "指定底模"),
    ]),
    ("查询", [
        ("表情包.列表", "查看全部情绪与配文"),
        ("表情包.帮助", "显示这张菜单"),
    ]),
]


def command_menu():
    return {"title": "疯鼠表情包指令",
            "sections": [{"section": name,
                          "items": [{"cmd": c, "desc": d} for c, d in items]}
                         for name, items in HELP_SECTIONS]}


def emotion_list_text():
    lines = ["可用情绪（%d 种）：" % len(EMOTIONS)]
    for k, (tag, caps) in EMOTIONS.items():
        lines.append("  %s  —  %s" % (k, "/".join(caps)))
    lines.append("")
    lines.append("别名：" + "、".join(sorted(EMOTION_ALIAS.keys())))
    return "\n".join(lines)
