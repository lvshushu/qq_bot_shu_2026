"""菜单图片渲染模块（Pillow）。

2026-10-16 改版：
  1. 默认**暗色主题**（`THEMES["dark"]`）——群里绝大多数人用深色模式，
     白底大图在深色气泡里很刺眼；`THEMES["light"]` 保留旧配色。
  2. 支持两级菜单：分组可带 `sub`（子菜单入口指令），渲染成分组标题下的
     「▶ 子菜单：画.帮助（共 N 条）」提示行。
  3. 新增 `subtitle` / `footer` 字段；`send_menu_image()` 统一负责发图
     （绝对 file:// URL + 整活 summary），避免各调用点各写一遍。
"""
import os
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont

# 主题配色：dark 为默认（深色模式友好），light 与旧版一致
THEMES = {
    "dark": {
        "bg": (23, 25, 31),            # 近黑蓝底
        "border": (255, 140, 0),       # 品牌橙描边
        "title": (255, 152, 34),
        "subtitle": (150, 156, 170),
        "section_fill": (255, 140, 0),
        "section_text": (24, 24, 28),  # 橙色块上用深字
        "cmd": (236, 238, 243),
        "desc": (143, 149, 163),
        "divider": (98, 66, 26),       # 压暗的橙，别太亮
        "dot": (255, 140, 0),
        "sub": (255, 186, 92),         # 子菜单提示行
        "footer": (128, 134, 148),
    },
    "light": {
        "bg": (255, 255, 255),
        "border": (255, 140, 0),
        "title": (255, 140, 0),
        "subtitle": (120, 120, 120),
        "section_fill": (255, 140, 0),
        "section_text": (255, 255, 255),
        "cmd": (40, 40, 40),
        "desc": (120, 120, 120),
        "divider": (255, 140, 0),
        "dot": (255, 140, 0),
        "sub": (214, 118, 0),
        "footer": (120, 120, 120),
    },
}

DEFAULT_THEME = "dark"


def get_font(size, bold=False):
    """获取中文字体，优先 data/font/ 目录，其次系统字体"""
    candidates = []

    # 1. 扫描 data/font/ 下的字体文件
    font_dir = os.path.join("data", "font")
    if os.path.isdir(font_dir):
        for fname in sorted(os.listdir(font_dir)):
            if fname.lower().endswith((".ttf", ".otf", ".ttc")):
                candidates.append(os.path.join(font_dir, fname))

    # 2. 系统字体回退
    candidates += [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ]

    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_menu(menu_config: dict, output_dir: str = "data/output/menu") -> str:
    """渲染菜单图片，返回文件路径（相对路径，调用方自行转 file:// 绝对 URL）。

    主题：`theme` 参数 > menu_config["theme"] > 默认 dark。
    描述文字的位置按命令实际宽度动态计算；命令过长时描述自动换到下一行，
    避免出现「命令与描述重叠」的排版问题。
    """
    os.makedirs(output_dir, exist_ok=True)

    title = menu_config.get("title", "指令菜单")
    subtitle = menu_config.get("subtitle", "")
    footer = menu_config.get("footer", "")
    sections = menu_config.get("sections", [])

    theme_name = menu_config.get("theme") or DEFAULT_THEME
    theme = THEMES.get(theme_name) or THEMES[DEFAULT_THEME]
    orange = theme["border"]
    white = theme["bg"]
    dark = theme["cmd"]
    gray = theme["desc"]

    # 布局参数
    width = 640
    padding = 30
    title_font = get_font(34, bold=True)
    subtitle_font = get_font(17)
    section_font = get_font(25, bold=True)
    cmd_font = get_font(22, bold=True)
    desc_font = get_font(18)
    sub_font = get_font(17)
    date_font = get_font(15)

    title_h = 48
    subtitle_h = 28
    section_h = 38
    item_h = 54
    sub_row_h = 28
    date_h = 28
    desc_line_h = 28
    min_desc_w = 130

    measure = ImageDraw.Draw(Image.new("RGB", (10, 10)))

    # 预排版：先算出每个条目的行高（描述是否会换到下一行）
    rows = []
    for section in sections:
        name = section.get("section", "")
        items = section.get("items", []) or []
        rows.append(("section", name, None, section_h))
        if section.get("sub"):
            rows.append(("sub", section["sub"], len(items), sub_row_h))
        for item in items:
            cmd = item.get("cmd", "")
            desc = item.get("desc", "")
            cmd_w = measure.textlength(cmd, font=cmd_font)
            desc_x = padding + 30 + cmd_w + 24
            if width - padding - desc_x < min_desc_w:
                rows.append(("item", cmd, desc, item_h + desc_line_h))
            else:
                rows.append(("item", cmd, desc, item_h))
        rows.append(("gap", None, None, 8))

    header_h = title_h + (subtitle_h if subtitle else 0)
    height = (padding * 2 + header_h + 24 + sum(row[3] for row in rows)
              + date_h + 16)

    img = Image.new("RGB", (width, height), white)
    draw = ImageDraw.Draw(img)

    # 描边（粗）
    border_w = 6
    draw.rounded_rectangle(
        [border_w, border_w, width - border_w, height - border_w],
        radius=18,
        outline=orange,
        width=border_w,
    )

    # 标题 + 副标题
    y = padding + 16
    tb = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((width - (tb[2] - tb[0])) / 2, y), title, font=title_font,
              fill=theme["title"])
    y += title_h
    if subtitle:
        sb = draw.textbbox((0, 0), subtitle, font=subtitle_font)
        draw.text(((width - (sb[2] - sb[0])) / 2, y + 2), subtitle,
                  font=subtitle_font, fill=theme["subtitle"])
        y += subtitle_h

    # 分隔线
    draw.line([padding, y + 6, width - padding, y + 6], fill=theme["divider"],
              width=3)
    y += 24

    for kind, cmd, desc, row_h in rows:
        if kind == "gap":
            y += row_h
            continue

        if kind == "section":
            stb = draw.textbbox((0, 0), cmd, font=section_font)
            sec_w = stb[2] - stb[0]
            draw.rounded_rectangle(
                [padding, y - 4, padding + sec_w + 28, y + section_h - 4],
                radius=6,
                fill=theme["section_fill"]
            )
            draw.text((padding + 14, y - 2), cmd, font=section_font,
                      fill=theme["section_text"])
            y += row_h
            continue

        if kind == "sub":
            text = "▶ 子菜单：%s（共 %s 条）" % (cmd, desc)
            draw.text((padding + 34, y + 2), text, font=sub_font,
                      fill=theme["sub"])
            y += row_h
            continue

        draw.text((padding + 10, y), "●", font=cmd_font, fill=theme["dot"])
        draw.text((padding + 30, y), cmd, font=cmd_font, fill=dark)

        cmd_w = draw.textlength(cmd, font=cmd_font)
        desc_x = padding + 30 + cmd_w + 24
        wrapped = (width - padding - desc_x) < min_desc_w
        if wrapped:
            desc_x = padding + 44
        max_desc_w = width - padding - desc_x

        text = desc or ""
        if draw.textlength(text, font=desc_font) > max_desc_w:
            while text and draw.textlength(text + "…", font=desc_font) > max_desc_w:
                text = text[:-1]
            text += "…"
        draw.text((desc_x, y + (desc_line_h if wrapped else 4)),
                  text, font=desc_font, fill=gray)
        y += row_h

    # 页脚（左）+ 时间（右）
    date_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    base_y = height - padding - date_h
    if footer:
        draw.text((padding, base_y + 4), footer, font=date_font,
                  fill=theme["footer"])
    dtb = draw.textbbox((0, 0), date_str, font=date_font)
    draw.text((width - padding - (dtb[2] - dtb[0]), base_y + 4),
              date_str, font=date_font, fill=theme["footer"])

    # 保存
    filename = f"menu_{datetime.now().strftime('%Y-%m-%d')}.png"
    filepath = os.path.join(output_dir, filename)
    img.save(filepath)
    return filepath


def send_menu_image(b_s, is_group, target_id, img_path, caption=None,
                    summary=None):
    """发送菜单图片：绝对 file:// URL + 可选整活 summary。

    相对路径必须先转绝对 URL，否则协议端按自己的根目录 stat 失败
    （2026-10-14 踩过的 retcode 100）。
    """
    path = str(img_path)
    if not path.startswith("file://"):
        path = "file://" + os.path.abspath(path).replace("\\", "/")
    chain = []
    if caption:
        chain = b_s.message_chain_make(caption)
    try:
        chain = b_s.message_chain_add_image(chain, path, summary)
    except TypeError:
        # 兼容还没升级签名（无 summary 参数）的 base_service
        chain = b_s.message_chain_add_image(chain, path)
    if is_group:
        b_s.sendmessage_group(int(target_id), chain)
    else:
        b_s.sendmeassage_friend(int(target_id), chain)
    return True
