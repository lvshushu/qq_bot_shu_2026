# -*- coding: utf-8 -*-
"""生图指令入口（2026-10-13 重写：后端 ComfyUI + 指令外置 + 落盘队列）。

链路：
    群/私聊消息 -> modules/*  -> submit_draw()
        -> core.draw_cmd.parse()          解析指令（张数/画风/质量/模型/比例/模式/子命令）
        -> services.deepseek_service      单次调用转译正负提示词（enhance_ex 带原始返回）
        -> core.draw_queue                落盘排队（24 小时宽限，不判超时）
            -> services.gpu_scheduler     显存准入 + 优先级
            -> services.gpu_arbiter       拿锁 + 确保 ComfyUI 就绪
            -> services.draw_service      ComfyUI 工作流
        -> 回调：发图 + 用时 +（可配置）提示词日志

2026-10-13 第二轮追加：
    1. 出图回执的合并转发里多一条「生图日志」文本（用户原始输入 + API 完整返回），
       配置项 `draw.reply_prompt_log` 可关。
    2. 图生图/图生视频支持「先发指令 → 再单独发图」，见 core/draw_pending.py（带超时回执）。
    3. `画.帮助` 渲染成菜单图片（复用 services.menu_render）。
    4. `画.质量` / `画.默认模型` 可查可改（管理员）。
"""
import asyncio
import datetime
import hashlib
import json
import os
import shutil
import threading
import time

import requests

from core import draw_cmd, draw_pending
from core.draw_log import log_draw
from core.draw_queue import DrawQueue, log_event
from services.deepseek_service import DeepSeekService
from services.draw_service import DrawService, parse_ratio

NL = chr(10)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "data", "config.json")
BACKUP_DIR = os.path.join(ROOT, "back_up")
REF_DIR = os.path.join(ROOT, "data", "output", "draw_ref")

DEFAULT_QUALITY_PRESETS = {"快": 12, "标准": 25, "高": 40, "极高": 60}

_queue = None
_queue_lock = threading.Lock()
_pending = {}
_pending_lock = threading.Lock()


def _cfg(b_s):
    try:
        return b_s.read_data("data/config.json") or {}
    except Exception:
        return {}


def _node_uin(b_s):
    """合并转发节点 uin：使用配置中的 bot_qq；未登录时返回空串。"""
    try:
        cfg = b_s.read_data("data/config.json") or {}
        return str(cfg.get("bot_qq") or "")
    except Exception:
        return ""


def _do_send(b_s, is_group, tid, chain):
    if is_group:
        b_s.sendmessage_group(tid, chain)
    else:
        b_s.sendmeassage_friend(tid, chain)


def _abs_file_url(path):
    """把本地文件路径转成协议端能识别的 file:// 绝对 URL。

    踩坑（2026-10-14）：菜单渲染返回的是**相对路径**（`data/output/menu/sticker/xxx.png`），
    直接拼 `file://` 会让协议端按自己的根目录去找，报
    `UNKNOWN: unknown error, stat '\\\\data\\output\\...'` 且整条消息发送失败（retcode 100）。
    """
    p = str(path)
    if p.startswith("file://"):
        return p
    if not os.path.isabs(p):
        p = os.path.abspath(p)
    return "file://" + p.replace("\\", "/")


def _send(b_s, is_group, target_id, text=None, img_paths=None, log_text=None):
    """群/私聊发送。出图(img_paths)走合并转发，可再附一条纯文本节点(log_text)。"""
    tid = int(target_id)
    try:
        imgs = img_paths or []
        if imgs:
            nodes = []
            for idx, img in enumerate(imgs):
                f = _abs_file_url(img)
                chain = b_s.message_chain_make_image(f)
                if idx == 0 and text:
                    chain = b_s.message_chain_add_text(chain, text)
                nodes.append(b_s.forward_node("旅鼠", _node_uin(b_s), chain))
            if log_text:
                chain = b_s.message_chain_make(log_text)
                nodes.append(b_s.forward_node("旅鼠", _node_uin(b_s), chain))
            if hasattr(b_s, "send_forward_msg"):
                mt = "group" if is_group else "private"
                b_s.send_forward_msg(mt, tid, nodes, source="疯鼠的AI绘画")
            elif is_group:
                b_s.send_group_forward_msg(tid, nodes)
            else:
                b_s.sendmessage_friend_zhuanfa(tid, {"user_id": tid, "messages": nodes})
        elif text:
            _do_send(b_s, is_group, tid, b_s.message_chain_make(text))
    except Exception:
        pass


def _send_image_direct(b_s, is_group, target_id, text, img_path, summary=None):
    """直接发一张图（菜单用），不走合并转发。失败则退化成纯文本。

    summary: 图片段的整活摘要（协议端透传给 QQ 客户端），可选。
    """
    try:
        if img_path and os.path.exists(img_path):
            chain = b_s.message_chain_make(text) if text else []
            try:
                chain = b_s.message_chain_add_image(chain, _abs_file_url(img_path),
                                                    summary)
            except TypeError:
                # 兼容还没升级签名（无 summary 参数）的 base_service
                chain = b_s.message_chain_add_image(chain, _abs_file_url(img_path))
            _do_send(b_s, is_group, target_id, chain)
            return True
    except Exception:
        pass
    if text:
        _do_send(b_s, is_group, target_id, b_s.message_chain_make(text))
    return False


def _reply(b_s, is_group, target_id, text):
    _do_send(b_s, is_group, int(target_id), b_s.message_chain_make(text))


# --------------------------------------------------------------------------
# 提示词日志（转发里的那条文本）
# --------------------------------------------------------------------------
def _prompt_log_text(task, dcfg):
    meta = task.prompt_meta or {}
    limit = int(dcfg.get("reply_prompt_log_max_chars", 1500))
    raw = meta.get("raw")
    if raw is None:
        raw = "（本次未调用扩写 API：%s）" % (meta.get("api_error") or "未配置 key")
    raw = str(raw)
    if len(raw) > limit:
        raw = raw[:limit] + NL + "…（已截断，共 %d 字）" % len(str(meta.get("raw") or ""))
    lines = [
        "【生图日志】",
        "用户原始输入：" + (task.user_text or ""),
        "画风：%s   模型：%s" % (task.style or "-", task.kwargs.get("model") or "-"),
        "步数：%s   CFG：%s   尺寸：%sx%s"
        % (task.kwargs.get("steps"), task.kwargs.get("cfg"),
           task.kwargs.get("width"), task.kwargs.get("height")),
        "",
        "正提示词：" + (task.prompt or ""),
        "负提示词：" + (task.negative_prompt or ""),
        "",
        "扩写 API 完整返回（%s）：" % (meta.get("model") or "-"),
        raw,
    ]
    return NL.join(lines)


# --------------------------------------------------------------------------
# 完成回调
# --------------------------------------------------------------------------
def _on_done(task):
    with _pending_lock:
        ctx = _pending.pop(task.local_id, None)
    if not ctx:
        return
    b_s = ctx["b_s"]
    is_group = ctx["is_group"]
    target_id = ctx["target_id"]
    dcfg = ctx.get("dcfg") or {}
    res = task.result or {}
    st = task.status
    imgs = res.get("images") or []
    cap = ctx.get("caption") or None
    if st == "done" and imgs and cap and cap.get("text"):
        try:
            from core.sticker import render_caption
            imgs = [render_caption(p, cap["text"], cap.get("position", "bottom"))
                    for p in imgs]
        except Exception:
            pass
    wait_s = task.wait_seconds()
    gen_s = task.gen_seconds()
    total_s = task.total_seconds()
    est = task.est_sec

    if st == "done" and imgs:
        log_text = None
        if dcfg.get("reply_prompt_log", True):
            try:
                log_text = _prompt_log_text(task, dcfg)
            except Exception:
                log_text = None
        _send(b_s, is_group, target_id, img_paths=imgs, log_text=log_text)
        est_txt = ("%d" % est) if est is not None else "?"
        msg = ("生图完成" + NL
               + "等待 %.1f 秒（预估 %s 秒）" + NL
               + "生图耗时 %.1f 秒" + NL
               + "总计 %.1f 秒") % (wait_s, est_txt, gen_s, total_s)
        _send(b_s, is_group, target_id, text=msg)
    elif st == "expired":
        _send(b_s, is_group, target_id, text=(
            "生图排队超时（超过配置的保留时长仍未轮到），已自动取消。" + NL
            + "任务号 %s，可重新发起。" % task.local_id))
    elif st == "cancelled":
        _send(b_s, is_group, target_id, text="生图已取消：%s" % task.local_id)
    else:
        _send(b_s, is_group, target_id, text=(
            "生图失败: %s" % (task.error or res.get("status") or "unknown")))

    try:
        log_draw(b_s, {
            "task_id": task.local_id,
            "comfy_prompt_id": res.get("task_id"),
            "user_input": task.user_text,
            "positive": task.prompt,
            "negative": task.negative_prompt,
            "expand_raw": (task.prompt_meta or {}).get("raw"),
            "image_number": task.image_number,
            "status": st,
            "images": imgs,
            "wait_sec": round(wait_s, 2),
            "gen_sec": round(gen_s, 2),
            "total_sec": round(total_s, 2),
            "est_sec": est,
            "style": task.style,
            "model": task.kwargs.get("model"),
            "mode": task.kwargs.get("mode"),
            "is_group": task.is_group,
            "target_id": task.target_id,
        })
    except Exception:
        pass


def get_queue(b_s):
    global _queue
    with _queue_lock:
        if _queue is None:
            cfg = _cfg(b_s)
            dcfg = cfg.get("draw", {}) or {}
            gcfg = cfg.get("gpu", {}) or {}
            interval = float(dcfg.get("queue_interval_sec", 3))
            svc = DrawService(base_url=dcfg.get("comfy_api"),
                              output_dir=dcfg.get("comfy_output_dir"))
            _queue = DrawQueue(draw_service=svc, interval_sec=interval,
                               callback=_on_done,
                               max_age_hours=float(gcfg.get("queue_max_age_hours", 24)))
            _queue.start()
        return _queue


# --------------------------------------------------------------------------
# 参考图
# --------------------------------------------------------------------------
def _download_ref(url, timeout=30):
    try:
        os.makedirs(REF_DIR, exist_ok=True)
        ext = ".png"
        low = url.split("?")[0].lower()
        for e in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            if low.endswith(e):
                ext = e
                break
        dest = os.path.join(REF_DIR,
                            hashlib.md5(url.encode("utf-8")).hexdigest() + ext)
        if os.path.exists(dest) and os.path.getsize(dest) > 1024:
            return dest
        r = requests.get(url, timeout=timeout, stream=True)
        if r.status_code != 200:
            return None
        with open(dest, "wb") as f:
            for c in r.iter_content(65536):
                if c:
                    f.write(c)
        return dest if os.path.getsize(dest) > 1024 else None
    except Exception:
        return None


# --------------------------------------------------------------------------
# 配置写入（备份 -> 原子写 -> 回读校验）
# --------------------------------------------------------------------------
def _save_config(cfg):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    shutil.copy2(CONFIG_PATH, os.path.join(
        BACKUP_DIR, "config_%s.json.bak" % stamp))
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=4)
    os.replace(tmp, CONFIG_PATH)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        json.load(f)


def _can_manage(cfg, sender_id):
    try:
        if int(sender_id or 0) == int(cfg.get("bot_qq", 0)):
            return True
        return bool(cfg.get("开放管理", False))
    except Exception:
        return False


def _quality_presets(dcfg):
    presets = dcfg.get("quality_presets") or {}
    out = dict(DEFAULT_QUALITY_PRESETS)
    for k, v in presets.items():
        try:
            out[str(k)] = int(v)
        except Exception:
            pass
    return out


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------
def _cmd_help(b_s, is_group, target_id):
    try:
        from services.menu_render import render_menu
        from services.menu_summary import random_summary
        img = render_menu(draw_cmd.command_menu(), output_dir="data/output/menu/draw")
        if _send_image_direct(b_s, is_group, target_id, "生图指令菜单：", img,
                              summary=random_summary()):
            return
    except Exception:
        pass
    _reply(b_s, is_group, target_id, "生图指令：" + NL + NL.join(draw_cmd.HELP_LINES))


def _cmd_models(b_s, is_group, target_id, dcfg, q):
    alias = dcfg.get("model_alias") or {}
    routes = dcfg.get("model_routes") or {}
    txt = ["画风 -> 模型："]
    for k, v in sorted(routes.items()):
        txt.append("  %s -> %s" % (k, v))
    if alias:
        txt.append("模型别名：")
        for k, v in sorted(alias.items()):
            txt.append("  %s -> %s" % (k, v))
    try:
        avail = q._svc.checkpoints()
        if avail:
            txt.append("后端可用底模：")
            for a in avail:
                txt.append("  " + a)
    except Exception:
        pass
    _reply(b_s, is_group, target_id, NL.join(txt))


def _cmd_queue(b_s, is_group, target_id, q):
    st = q.status()
    rows = q.list_tasks(10)
    txt = ["生图队列：排队 %d，当前 %s" % (st["waiting"], st["current_id"] or "空闲")]
    for r in rows:
        txt.append("  %s  等待%.1f分钟  %s  %s"
                   % (r["id"], r["age_min"], r["status"], (r["user_text"] or "")[:16]))
    _reply(b_s, is_group, target_id, NL.join(txt))


def _cmd_status(b_s, is_group, target_id, q, dcfg):
    from services import gpu_scheduler
    st = q.status()
    g = gpu_scheduler.status()
    lk = g.get("lock") or {}
    txt = ["生图状态：",
           "  队列：排队 %d，当前 %s" % (st["waiting"], st["current_id"] or "空闲"),
           "  显存：可用 %s MiB / 共 %s MiB（准入线 %s）"
           % (g.get("vram_free_mb"), g.get("vram_total_mb"), g.get("vram_min_free_mb")),
           "  默认模型：%s   默认精细度：%s（%s 步）"
           % (dcfg.get("default_model"), dcfg.get("default_quality"),
              _quality_presets(dcfg).get(str(dcfg.get("default_quality")), "?")),
           "  GPU 锁持有者：%s（语音等待 %s，生图等待 %s）"
           % (lk.get("owner") or "空闲", lk.get("waiting_voice"), lk.get("waiting_draw")),
           "  最近调度事件："]
    for ev in (g.get("recent") or [])[-5:]:
        txt.append("    %s %s" % (ev.get("ts", "")[-8:], ev.get("event", "")))
    _reply(b_s, is_group, target_id, NL.join(txt))


def _cmd_quality(b_s, is_group, target_id, dcfg, cfg, arg, sender_id):
    presets = _quality_presets(dcfg)
    cur = str(dcfg.get("default_quality") or "标准")
    if not arg:
        rows = ["默认精细度：%s（%s 步）" % (cur, presets.get(cur, "?"))]
        rows.append("可选档位：" + "、".join(
            "%s=%s步" % (k, v) for k, v in sorted(presets.items(), key=lambda x: x[1])))
        rows.append("改默认：画.质量.设置.<档位>")
        _reply(b_s, is_group, target_id, NL.join(rows))
        return
    if not _can_manage(cfg, sender_id):
        _reply(b_s, is_group, target_id, "没有权限改默认精细度。")
        return
    if arg not in presets:
        _reply(b_s, is_group, target_id,
               "未知档位 %s。可选：%s" % (arg, "、".join(presets.keys())))
        return
    try:
        cfg.setdefault("draw", {})["default_quality"] = arg
        _save_config(cfg)
    except Exception as e:
        _reply(b_s, is_group, target_id, "写入失败：%s" % e)
        return
    log_event(event="set_default_quality", value=arg, steps=presets[arg],
              sender=sender_id)
    _reply(b_s, is_group, target_id,
           "默认精细度已改为 %s（%s 步），立即生效。" % (arg, presets[arg]))


def _cmd_default_model(b_s, is_group, target_id, dcfg, cfg, arg, sender_id):
    alias = dcfg.get("model_alias") or {}
    cur = dcfg.get("default_model")
    if not arg:
        rows = ["默认模型：%s" % cur, "模型别名："]
        for k, v in sorted(alias.items()):
            rows.append("  %s -> %s" % (k, v))
        rows.append("改默认：画.默认模型.设置.<别名>")
        _reply(b_s, is_group, target_id, NL.join(rows))
        return
    if not _can_manage(cfg, sender_id):
        _reply(b_s, is_group, target_id, "没有权限改默认模型。")
        return
    target = alias.get(arg)
    if not target:
        _reply(b_s, is_group, target_id,
               "未知别名 %s。可用：%s" % (arg, "、".join(sorted(alias.keys()))))
        return
    try:
        cfg.setdefault("draw", {})["default_model"] = target
        _save_config(cfg)
    except Exception as e:
        _reply(b_s, is_group, target_id, "写入失败：%s" % e)
        return
    log_event(event="set_default_model", value=target, sender=sender_id)
    _reply(b_s, is_group, target_id, "默认模型已改为 %s，立即生效。" % target)


# --------------------------------------------------------------------------
# 组装并提交任务
# --------------------------------------------------------------------------
async def _dispatch(b_s, logger, is_group, target_id, cmd, ref_path, cfg, dcfg, q,
                    sender_id=None):
    mode = cmd.mode
    if mode in ("video", "i2v") and not q._svc.has_node("ADE_AnimateDiffLoaderGen1"):
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "视频后端未就绪（缺 AnimateDiff 节点），暂时不可用。")
        return

    ds = DeepSeekService(api_key=cfg.get("deepseek_api_key", ""),
                         model=cfg.get("deepseek_model", "deepseek-flash"))
    meta = await asyncio.to_thread(ds.enhance_ex, cmd.content)
    parsed = meta.get("parsed") or {}
    pos = parsed.get("positive") or cmd.content
    neg = parsed.get("negative") or ""
    style = cmd.style or parsed.get("style") or "anime"

    alias = dcfg.get("model_alias") or {}
    routes = dcfg.get("model_routes") or {}
    model = None
    if cmd.model:
        model = alias.get(cmd.model) or cmd.model
    if not model:
        model = routes.get(style) or dcfg.get("default_model") or dcfg.get("model")

    style_defaults = (dcfg.get("style_defaults") or {}).get(style) or {}
    presets = _quality_presets(dcfg)
    qname = cmd.quality or str(dcfg.get("default_quality") or "")
    if cmd.quality and cmd.quality not in presets:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "未知精细度 %s。可选：%s" % (cmd.quality, "、".join(presets.keys())))
        return
    steps = presets.get(qname) if qname else None
    if steps is None:
        steps = style_defaults.get("steps")

    width, height = parse_ratio(cmd.ratio or dcfg.get("aspect_ratio", "竖"))
    diffusers_models = dcfg.get("diffusers_models") or []

    kwargs = {
        "model": model,
        "loader": "diffusers" if model in diffusers_models else "checkpoint",
        "performance": style_defaults.get("performance",
                                          dcfg.get("performance", "Speed")),
        "steps": steps,
        "cfg": style_defaults.get("cfg"),
        "sampler": style_defaults.get("sampler"),
        "scheduler": style_defaults.get("scheduler"),
        "lora": style_defaults.get("lora"),
        "lora_strength": style_defaults.get("lora_strength", 0.8),
        "vae": style_defaults.get("vae"),
        "width": width,
        "height": height,
        "aspect_ratio": cmd.ratio or dcfg.get("aspect_ratio", "竖"),
        "mode": mode,
        "prefix": "bot_%s" % style,
    }
    if mode in ("video", "i2v"):
        vcfg = dcfg.get("video") or {}
        # 视频步数必须与运动模块的蒸馏档位匹配（4 步模块用 12/25 步会出噪点与鬼影），
        # 所以默认不吃「精细度」档位；只有用户显式写了 画.质量.X 才覆盖。
        vsteps = int(presets.get(cmd.quality)) if cmd.quality in presets \
            else int(vcfg.get("steps", 4))
        kwargs.update({
            "steps": vsteps,
            "cfg": vcfg.get("cfg", 1.0),
            "sampler": vcfg.get("sampler", "euler"),
            "scheduler": vcfg.get("scheduler", "normal"),
            "frames": vcfg.get("frames", 24),
            "fps": vcfg.get("fps", 12),
            "context_length": vcfg.get("context_length", 16),
            "beta_schedule": vcfg.get("beta_schedule", "autoselect"),
            "vae": vcfg.get("vae") or style_defaults.get("vae"),
            "motion_model": vcfg.get("motion_model"),
            "width": vcfg.get("width", 512),
            "height": vcfg.get("height", 512),
            "prefix": "bot_video",
        })
        # AnimateDiff 运动模块只认 SD1.5 底模；视频/图生视频必须换成 SD1.5，
        # 否则 ComfyUI 会报 "intended for SD1.5 models, but the provided model is type SDXL"
        model = vcfg.get("model") or routes.get("sd15") or model
        kwargs["model"] = model
        kwargs["loader"] = "diffusers" if model in diffusers_models else "checkpoint"
    if mode in ("i2i", "i2v"):
        kwargs["ref_image"] = ref_path
        if mode == "i2v":
            # 图生视频要「保留参考图」，denoise 别给 1.0；同时按配置尺寸出图
            kwargs["denoise"] = float(vcfg.get("i2v_denoise", 0.65))
            kwargs["prefix"] = "bot_video_i2v"
        else:
            kwargs["denoise"] = float(dcfg.get("i2i_denoise", 0.6))
            kwargs["prefix"] = "bot_i2i"

    task = q.new_task(pos, neg, image_number=cmd.count if mode == "t2i" else 1,
                      **kwargs)
    task.user_text = cmd.content
    task.is_group = is_group
    task.target_id = int(target_id)
    task.prompt_meta = {
        "user_text": cmd.content,
        "positive": pos,
        "negative": neg,
        "style": style,
        "raw": meta.get("raw"),
        "api_model": meta.get("model"),
        "api_ok": meta.get("ok"),
        "api_error": meta.get("error"),
        "api_elapsed": meta.get("elapsed"),
    }
    st = q.status()
    busy = st.get("busy", 0)
    waiting = st.get("waiting", 0)
    wait_est, total_est = q.estimate_wait(waiting, kwargs["performance"],
                                          task.image_number, busy, model)
    task.est_sec = total_est
    task.style = style

    with _pending_lock:
        _pending[task.local_id] = {"b_s": b_s, "is_group": is_group,
                                   "target_id": target_id, "dcfg": dcfg}
    lid, pos_q = await asyncio.to_thread(q.submit, task)

    if not busy and waiting == 0:
        head = "正在生图（队列空闲，立即开始）"
    elif busy and waiting == 0:
        head = "前面 1 个任务正在生成，将自动接力"
    else:
        head = "已加入队列，前面还有 %d 个任务" % (waiting + busy)
    msg = ("生图任务已创建，task_id %s" + NL + "%s" + NL
           + "画风: %s  模型: %s  步数: %s" + NL
           + "预计排队 %d 秒，预计 %d 秒完成") % (
        lid, head, style, model, kwargs.get("steps"), wait_est, total_est)
    await asyncio.to_thread(_send, b_s, is_group, target_id, text=msg)


# --------------------------------------------------------------------------
# 等待参考图会话的后续处理（由 modules/* 在收到图片消息时调用）
# --------------------------------------------------------------------------
async def resume_pending(sess, data):
    b_s = sess["b_s"]
    is_group = sess["is_group"]
    target_id = sess["target_id"]
    payload = sess.get("payload") or {}
    cmd = payload.get("cmd")
    if cmd is None:
        return False
    url = draw_pending.first_image_url(data)
    ref = await asyncio.to_thread(_download_ref, url) if url else None
    if not ref:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id, "参考图下载失败，请重发。")
        return True
    cfg = _cfg(b_s)
    dcfg = cfg.get("draw", {}) or {}
    q = get_queue(b_s)
    try:
        await _dispatch(b_s, sess.get("logger"), is_group, target_id, cmd, ref,
                        cfg, dcfg, q, sender_id=payload.get("sender_id"))
    except Exception as e:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "参考图已收到，但提交失败：%s" % e)
    return True


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------
async def submit_sticker(b_s, logger, is_group, target_id, raw_text, data=None,
                         sender_id=None):
    """疯鼠表情包入口（独立于 画. 的一套指令，形象取自 ComfyUI 工作流）。"""
    from core import sticker as sticker_mod
    if is_group:
        try:
            gcfg = b_s.read_data("data/group/config.json") or {}
            allow = (gcfg.get("功能", {}) or {}).get("画", []) or []
            if int(target_id) not in [int(x) for x in allow]:
                return
        except Exception:
            return

    req = sticker_mod.parse(raw_text)
    cfg = _cfg(b_s)
    dcfg = cfg.get("draw", {}) or {}
    scfg = dcfg.get("sticker", {}) or {}
    if not req.ok:
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "没认出这个情绪。可用：%s" % "、".join(sticker_mod.EMOTIONS.keys()))
        return
    if req.action == "帮助":
        try:
            from services.menu_render import render_menu
            from services.menu_summary import random_summary
            img = await asyncio.to_thread(
                render_menu, sticker_mod.command_menu(),
                output_dir="data/output/menu/sticker")
            if await asyncio.to_thread(
                    _send_image_direct, b_s, is_group, target_id,
                    "疯鼠表情包指令：", img, summary=random_summary()):
                return
        except Exception:
            pass
        lines = ["疯鼠表情包指令："]
        for sec, items in sticker_mod.HELP_SECTIONS:
            lines.append("")
            lines.append("〔%s〕" % sec)
            for c, d in items:
                lines.append("  %s  %s" % (c, d))
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id, NL.join(lines))
        return
    if req.action == "列表":
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            sticker_mod.emotion_list_text())
        return

    sticker_mod.resolve_random(req)

    alias = dcfg.get("model_alias") or {}
    model = alias.get(req.model) or req.model or scfg.get("model") \
        or dcfg.get("default_model")
    pos, neg, face = sticker_mod.build_prompt(req, scfg.get("extra_quality", ""),
                                              scfg.get("extra_negative", ""))
    width = int(scfg.get("width", 768))
    height = int(scfg.get("height", 768))
    steps = int(scfg.get("steps", 28))
    kwargs = {
        "model": model,
        "loader": "diffusers" if model in (dcfg.get("diffusers_models") or [])
                  else "checkpoint",
        "steps": steps, "cfg": float(scfg.get("cfg", 5.5)),
        "sampler": scfg.get("sampler", "dpmpp_2m_sde_gpu"),
        "scheduler": scfg.get("scheduler", "karras"),
        "width": width, "height": height,
        "aspect_ratio": "%d*%d" % (width, height),
        "mode": "t2i", "prefix": "sticker_%s" % req.emotion.replace("=", ""),
    }
    if scfg.get("lora"):
        kwargs["lora"] = scfg["lora"]
        kwargs["lora_strength"] = float(scfg.get("lora_strength", 0.8))

    q = get_queue(b_s)
    task = q.new_task(pos, neg, image_number=1, **kwargs)
    task.user_text = "表情包:%s" % req.emotion
    task.is_group = is_group
    task.target_id = int(target_id)
    task.style = "sticker"
    task.prompt_meta = {
        "user_text": raw_text, "positive": pos, "negative": neg,
        "style": "sticker", "raw": None, "api_model": None, "api_ok": None,
        "api_error": "表情包不调用扩写 API（形象来自 ComfyUI 工作流的固定提示词）",
        "sticker": {"emotion": req.emotion, "q": req.q_version,
                    "caption": req.caption, "position": req.position,
                    "text": req.caption_text},
    }
    st = q.status()
    wait_est, total_est = q.estimate_wait(st.get("waiting", 0), "sticker", 1,
                                          st.get("busy", 0), model)
    task.est_sec = total_est
    with _pending_lock:
        _pending[task.local_id] = {
            "b_s": b_s, "is_group": is_group, "target_id": target_id, "dcfg": dcfg,
            "caption": {"text": req.caption_text if req.caption else None,
                        "position": req.position or "bottom"},
        }
    lid, _pos = await asyncio.to_thread(q.submit, task)
    await asyncio.to_thread(
        _reply, b_s, is_group, target_id,
        "表情包开工：%s%s%s%s" % (
            req.emotion,
            "（Q版）" if req.q_version else "",
            "（配文：%s，%s）" % (req.caption_text, req.position)
            if req.caption and req.caption_text else "（无字）",
            NL + "task_id %s，预计 %d 秒" % (lid, total_est)))


async def submit_draw(b_s, logger, is_group, target_id, raw_text, data=None,
                      sender_id=None):
    if is_group:
        try:
            gcfg = b_s.read_data("data/group/config.json") or {}
            allow = (gcfg.get("功能", {}) or {}).get("画", []) or []
            if int(target_id) not in [int(x) for x in allow]:
                return  # 未开启，静默不回复
        except Exception:
            return

    cfg = _cfg(b_s)
    dcfg = cfg.get("draw", {}) or {}
    max_images = int(dcfg.get("max_images", 4))
    default_images = int(dcfg.get("default_images", 1))
    q = get_queue(b_s)

    # 传进来的必须是**完整原始消息**（含「画.」前缀），前缀解析在 draw_cmd 里统一做
    cmd = draw_cmd.parse(raw_text, max_images=max_images,
                         default_images=default_images)

    if cmd.action in ("队列", "状态", "帮助", "模型", "取消", "质量", "默认模型"):
        if cmd.action == "帮助":
            await asyncio.to_thread(_cmd_help, b_s, is_group, target_id)
        elif cmd.action == "模型":
            await asyncio.to_thread(
                _cmd_models, b_s, is_group, target_id, dcfg, q)
        elif cmd.action == "队列":
            await asyncio.to_thread(
                _cmd_queue, b_s, is_group, target_id, q)
        elif cmd.action == "状态":
            await asyncio.to_thread(
                _cmd_status, b_s, is_group, target_id, q, dcfg)
        elif cmd.action == "取消":
            res = q.cancel(cmd.cancel_id or "")
            await asyncio.to_thread(
                _reply, b_s, is_group, target_id,
                "已取消 %s" % cmd.cancel_id if res else "没找到任务 %s" % cmd.cancel_id)
        elif cmd.action == "质量":
            await asyncio.to_thread(
                _cmd_quality, b_s, is_group, target_id, dcfg, cfg,
                cmd.sub_arg, sender_id)
        elif cmd.action == "默认模型":
            await asyncio.to_thread(
                _cmd_default_model, b_s, is_group, target_id, dcfg, cfg,
                cmd.sub_arg, sender_id)
        return

    if cmd.action in ("usage", "error"):
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "用法: 画. <内容>" + NL + NL.join(draw_cmd.HELP_LINES))
        return
    if cmd.action == "hint":
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "这条看着像指令但没读懂。正确写法：" + NL + (cmd.error or "")
            + NL + "（画.帮助 看全部指令）")
        return
    if not cmd.ok:
        return

    mode = cmd.mode
    if mode in ("i2i", "i2v"):
        url = draw_pending.first_image_url(data)
        if url:
            ref_path = await asyncio.to_thread(_download_ref, url)
            if not ref_path:
                await asyncio.to_thread(
                    _reply, b_s, is_group, target_id,
                    "参考图下载失败，请重发。")
                return
            await _dispatch(b_s, logger, is_group, target_id, cmd, ref_path,
                            cfg, dcfg, q, sender_id=sender_id)
            return
        # 没带图：登记等待会话，等用户下一条消息把图发过来
        ttl = int(dcfg.get("pending_image_timeout_sec", draw_pending.TTL_DEFAULT))
        remind = int(dcfg.get("pending_image_remind_sec", draw_pending.REMIND_DEFAULT))
        draw_pending.register(b_s, is_group, target_id,
                              {"cmd": cmd, "sender_id": sender_id},
                              ttl_sec=ttl, remind_sec=remind, logger=logger)
        kind = "图生视频" if mode == "i2v" else "图生图"
        await asyncio.to_thread(
            _reply, b_s, is_group, target_id,
            "已记下%s需求：%s%s"
            "请在 %d 秒内把参考图发到本会话（也可以把图和指令写在同一条消息里）。"
            % (kind, cmd.content, NL, ttl))
        return

    await _dispatch(b_s, logger, is_group, target_id, cmd, None, cfg, dcfg, q,
                    sender_id=sender_id)
