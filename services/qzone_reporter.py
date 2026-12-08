# -*- coding: utf-8 -*-
"""说说整合发布器。

流程
    当天素材群消息（group_archive 归档）
      -> 规则硬筛（隐私 / 指令 / 广告 / 重复 一律丢弃，宁可漏发）
      -> 互动信号打分
      -> DeepSeek 终审并整合成一条文案
      -> 组装（末尾固定标注）-> 定时发表到 QQ 空间

配置：data/config.json 的 "qzone" 段
运行数据：data/qzone/（已被 .gitignore 隔离，不入版本库）

纪律
    * 本模块所有对外函数都不抛异常，失败只记 reporter.log；
    * 发布失败不重试超过 3 次，且绝不因为发布失败影响机器人其他功能。
"""
import json
import hashlib
import os
import re
import threading
import time
from datetime import datetime, timedelta

from services import group_archive
from services.deepseek_service import DeepSeekService
from services.qzone_service import QzoneService, UGC_RIGHT_PRIVATE, is_ok

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QZONE_DIR = os.path.join(PROJECT_ROOT, "data", "qzone")
STATE_FILE = os.path.join(QZONE_DIR, "state.json")
PENDING_FILE = os.path.join(QZONE_DIR, "pending.json")
CANDIDATE_DIR = os.path.join(QZONE_DIR, "candidates")
LOG_FILE = os.path.join(QZONE_DIR, "reporter.log")

DEFAULT_SIGNATURE = "——该说说由疯鼠机器人整合发布"
POST_WINDOW_MINUTES = 30
MAX_PUBLISH_RETRY = 3
# 同一个发布时段最多尝试几次；否则失败会在 30 分钟窗口内每 30 秒重试一次
MAX_SLOT_ATTEMPTS = 3

# 送模型的候选数量：文字 40 条 + 图片 6 张，足够挑出 1-3 条（省 token）
DEFAULT_TEXT_POOL = 40
DEFAULT_IMAGE_POOL = 6
# 候选来源天数：>1 时合并最近几天的归档，避免深夜发布时段跨零点后素材作废
DEFAULT_CANDIDATE_DAYS = 2
# 一条说说里最多挑几张图片（防止表情包把正文挤掉）
DEFAULT_MAX_PICKED_IMAGES = 1
# 实测：reasoning_effort=none 时同一个挑选任务 completion 从 2897 降到 9，
# 耗时从 14s 降到 1.5s，选择结果几乎一致 —— 隐藏的 reasoning 才是 token 大头。
DEFAULT_REASONING_EFFORT = "none"
IMAGE_MAX_SIDE = 512
_state_lock = threading.RLock()
_log_lock = threading.Lock()
_award_lock = threading.Lock()
_award_running = False
_started = False

# ---------- 规则硬筛配置（宁可漏发：命中即丢弃，不交给模型判断） ----------

_COMMAND_WORDS = (
    "画", "赞我", "今日运势", "天气", "点歌", "ping",
    "造假", "代号", "删除代号", "鼠哥菜单", "重新渲染菜单",
    "配置功能", "启用功能", "删除功能", "启用全部功能", "禁用全部功能",
    "素材群", "说说",
)

_PRIVACY_PATTERNS = (
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),            # 手机号
    re.compile(r"\d{17}[\dXx]"),                          # 身份证
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),                # 银行卡
    re.compile(r"(?<!\d)\d{8,12}(?!\d)"),                 # 疑似 QQ 号
    re.compile(r"[\w.\-+]+@[\w\-]+\.[A-Za-z]{2,}"),       # 邮箱
    re.compile(r"@\d{5,}"),                               # @某人（含 QQ 号）
    re.compile(r"(身份证|银行卡|手机号|电话号码|家庭住址|住址|学号|工号|密码)"),
    re.compile(r"(http|https|www\.)", re.I),              # 链接
    re.compile(r"(草泥马|傻逼|煞笔|尼玛|操你|fuck|nmsl|死全家)", re.I),
    re.compile(r"(代购|加微信|加V|扫码|优惠券|兼职|刷单|返利|点击链接)"),
)

# 召回用关键词：只用来把候选缩到几十条，最终判定交给模型
_TARGET_KEYWORDS = ("疯狂星期四", "肯德基", "KFC", "kfc", "v我50", "V我50",
                    "星期四", "段子", "文案", "梗图", "表情包")
_JOKE_WORDS = ("离谱", "绝了", "无语", "什么鬼", "绷不住", "笑死", "抽象", "服了",
               "逆天", "卧槽", "我不理解", "笑不活了", "乐", "草", "麻了")

def pick_prompt(cfg):
    """挑选提示词，三条判据都可在 data/config.json 的 qzone 段里改。"""
    want = cfg.get("want") or "有趣图片、表情包、风景图、疯狂星期四文案、吐槽文案、抽象语录"
    avoid = cfg.get("avoid") or "日常分享、游戏分享、碎碎念、技术讨论、接话、提问"
    image_rule = cfg.get("image_rule") or "附图是候选里的图片，按「好看、不刻意丑化、或配文有意思」挑"
    max_images = int(cfg.get("max_picked_images") or DEFAULT_MAX_PICKED_IMAGES)
    return (
        "从候选里挑 1-3 条发到 QQ 空间，只输出 JSON {\"pick\":[编号]}。\n"
        "要：" + want + "。\n"
        "不要：" + avoid + "。\n"
        "优先挑纯文字：疯狂星期四文案、吐槽文案、抽象语录。\n"
        "抽象语录 = 荒诞、无厘头、越离谱越好、但单独拿出来有传播力的句子；"
        "日常流水账（今天吃了什么/去了哪）、技术讨论、接话追问都不算抽象。\n"
        "图片最多挑 " + str(max_images) + " 张：" + image_rule + "。\n"
        "宁缺毋滥：都不合格就输出 {\"pick\":[]}。"
    )


def image_data_url(path, max_side=IMAGE_MAX_SIDE, quality=75):
    """把本地图片压成 data URL（限制最长边以降低视觉 token）。失败返回 None。"""
    try:
        raw = None
        try:
            from PIL import Image
        except Exception:
            Image = None
        if Image is not None:
            from io import BytesIO
            with Image.open(path) as img:
                img = img.convert("RGB")
                width, height = img.size
                scale = min(1.0, float(max_side) / max(width, height))
                if scale < 1.0:
                    img = img.resize((max(1, int(width * scale)), max(1, int(height * scale))))
                buffer = BytesIO()
                img.save(buffer, format="JPEG", quality=quality)
                raw = buffer.getvalue()
        if raw is None:
            with open(path, "rb") as handle:
                raw = handle.read()
        import base64
        return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        return None


def pick_candidates(candidates, api_key, model, reasoning_effort=DEFAULT_REASONING_EFFORT,
                    cfg=None):
    """一次调用完成挑选：候选清单 + 少量附图交给模型，只让它回编号。"""
    if not api_key or not candidates:
        return []
    lines = []
    for item in candidates:
        if item.get("_kind") == "text":
            lines.append("{}. [{}] {}".format(item["_no"], item.get("time") or "",
                                              str(item.get("text") or "").strip()[:120]))
        else:
            lines.append("{}. [{}] （图片，见附图 {}）".format(
                item["_no"], item.get("time") or "", item["_no"]))

    parts = [{"type": "text", "text": "候选：\n" + "\n".join(lines)}]
    attached = 0
    for item in candidates:
        if item.get("_kind") != "image":
            continue
        images = item.get("_images") or []
        local = images[0].get("local") if images else None
        if not local or not os.path.exists(local):
            continue
        url = image_data_url(local)
        if not url:
            continue
        parts.append({"type": "text", "text": "附图 {}：".format(item["_no"])})
        parts.append({"type": "image_url", "image_url": {"url": url}})
        attached += 1

    service = DeepSeekService(api_key=api_key, model=model, timeout=180)
    verdict = service.judge_content(pick_prompt(cfg or {}), parts, temperature=0.2,
                                    reasoning_effort=reasoning_effort)
    picked = []
    for raw in (verdict.get("pick") or []):
        try:
            number = int(raw)
        except (TypeError, ValueError):
            continue
        for item in candidates:
            if item["_no"] == number and item not in picked:
                picked.append(item)
                break
    log("挑选完成：候选 {} 条（附图 {} 张）-> 选中 {}".format(
        len(candidates), attached, [item["_no"] for item in picked]))
    return picked

def log(message):
    """写一行日志到 data/qzone/reporter.log（不再打印到 stderr，避免控制台阻塞后台线程）。"""
    line = "[{}] [qzone] {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message)
    try:
        os.makedirs(QZONE_DIR, exist_ok=True)
        with _log_lock:
            with open(LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:
        pass


def load_config():
    return group_archive.load_qzone_config()


# ---------- 状态 ----------

def load_state():
    with _state_lock:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as handle:
                state = json.load(handle)
                return state if isinstance(state, dict) else {}
        except Exception:
            return {}


def save_state(state):
    with _state_lock:
        try:
            os.makedirs(QZONE_DIR, exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, STATE_FILE)
        except Exception as exc:
            log("状态写入失败: {}".format(exc))


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
            return data if data is not None else default
    except Exception:
        return default


def _write_json(path, payload):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as exc:
        log("写入 {} 失败: {}".format(os.path.basename(path), exc))
        return False


# ---------- 筛选 ----------

def _is_command(text):
    head = text.lstrip("/.。 ").strip()
    for word in _COMMAND_WORDS:
        if head == word or head.startswith(word + ".") or head.startswith(word + " "):
            return True
    return False


def _hit_privacy(text):
    for pattern in _PRIVACY_PATTERNS:
        if pattern.search(text):
            return pattern.pattern[:24]
    return ""


def _normalize(text):
    return re.sub(r"\s+", "", text or "")


def _recent_published_texts(limit=60):
    data = _read_json(os.path.join(QZONE_DIR, "published.json"), [])
    if not isinstance(data, list):
        return set()
    return {_normalize(item.get("caption", "")) for item in data[-limit:] if isinstance(item, dict)}


def rule_filter(records, seen_texts):
    """第一级：规则硬筛。命中任何一条即丢弃（宁可漏发）。"""
    kept = []
    for record in records:
        # 合并转发里常有高质量文案，先把转发正文并进 text 再判断
        text = group_archive.enrich_text(record).strip()
        record = dict(record, text=text)
        images = [img for img in (record.get("images") or [])
                  if os.path.exists(img.get("local") or "")]
        has_image = bool(images)
        if not text and not has_image:
            continue
        # 转发内容天然较长，放宽上限，否则读出来的转发文案会被长度规则丢掉
        max_len = 300 if record.get("forwards") else 150
        # 纯图片消息（表情包/风景图）正文就是 "[图片]"，不能按长度门槛砍掉
        if has_image:
            if len(text) > max_len:
                continue
        elif len(text) < 8 or len(text) > max_len:
            continue
        if "[CQ:at" in text or "[CQ:reply" in text or "[CQ:forward" in text:
            continue
        if _is_command(text):
            continue
        if _hit_privacy(text):
            continue
        # 去重：纯图片消息文本都长一样，必须把图片指纹并进去，否则只会剩一条
        key = _normalize(text)
        if has_image:
            key = key + "#" + str(images[0].get("md5") or "")
        if key in seen_texts:
            continue
        seen_texts.add(key)
        record = dict(record)
        record["_images"] = images
        kept.append(record)
    return kept


def _image_digest(item):
    """图片内容指纹：同图重复上传时 URL 不同，必须按文件内容判断。"""
    images = item.get("_images") or []
    if not images:
        return ""
    local = images[0].get("local")
    if local and os.path.exists(local):
        try:
            with open(local, "rb") as handle:
                head = handle.read(65536)
            return hashlib.md5(head + str(os.path.getsize(local)).encode()).hexdigest()
        except OSError:
            return ""
    return str(images[0].get("md5") or "")


def dedup_by_image(items):
    """按图片内容指纹去重，避免同一个表情包反复进候选。"""
    seen = set()
    out = []
    for item in items:
        if not item.get("_images"):
            out.append(item)
            continue
        digest = _image_digest(item)
        if digest and digest in seen:
            continue
        if digest:
            seen.add(digest)
        out.append(item)
    return out


def score_record(record, records, index):
    """第二级：召回打分 —— 只负责把「可能有料」的几十条捞出来。

    注意：这里**刻意不用「有人接话」当加分项**。它筛出来的是群里的热闹对话，
    也就是日常分享/游戏分享/碎碎念，正好是不要的那类内容。
    """
    score = 1.0
    tags = []
    text = record.get("text") or ""
    images = record.get("_images") or []

    if images:
        summaries = " ".join(str(img.get("summary") or "") for img in images)
        if "动画表情" in summaries:
            score += 3.0
            tags.append("表情包")
        else:
            score += 1.5
            tags.append("带图")

    if any(kw in text for kw in _TARGET_KEYWORDS):
        score += 3.0
        tags.append("目标文案")

    if any(word in text for word in _JOKE_WORDS):
        score += 1.0
        tags.append("有梗")

    length = len(text)
    if 8 <= length <= 40:
        score += 1.0
        tags.append("短句")
    elif length > 100:
        score -= 1.0
        tags.append("偏长")

    if text.startswith("[回复]"):
        score -= 1.0
        tags.append("接话")
    if re.search(r"@\d{5,}", text):
        score -= 1.0

    return score, tags


def collect_candidates(date_str, text_limit=DEFAULT_TEXT_POOL, image_limit=DEFAULT_IMAGE_POOL,
                       days=1):
    """规则硬筛 + 轻量打分，取「文字 / 图片」两条通道各前 N 条交给模型挑。

    days>1 时会合并最近若干天的归档：发布时段在深夜或机器人中途停过时，
    只取「当天」会导致刚过零点就把前一天攒的素材全部作废。
    """
    try:
        base_day = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        base_day = datetime.now()
    records = []
    for offset in range(max(1, int(days))):
        day = (base_day - timedelta(days=offset)).strftime("%Y-%m-%d")
        records.extend(r for r in group_archive.iter_records(day) if r)
    records.sort(key=lambda item: item.get("ts") or 0)
    seen = _recent_published_texts()
    kept = dedup_by_image(rule_filter(records, seen))
    scored = []
    for index, record in enumerate(kept):
        score, tags = score_record(record, kept, index)
        if record.get("date") and record.get("date") != date_str:
            score -= 1.0          # 往期素材略降权，同分优先当天
            tags.append("往期")
        item = dict(record)
        item["score"] = round(score, 2)
        item["tags"] = tags
        scored.append(item)
    scored.sort(key=lambda item: (item["score"], item.get("ts") or 0), reverse=True)

    text_pool = [item for item in scored if not item.get("_images")][:max(0, text_limit)]
    image_pool = [item for item in scored if item.get("_images")][:max(0, image_limit)]
    for number, item in enumerate(text_pool, 1):
        item["_no"] = number
        item["_kind"] = "text"
    for number, item in enumerate(image_pool, len(text_pool) + 1):
        item["_no"] = number
        item["_kind"] = "image"
    return text_pool + image_pool

def api_credentials(cfg):
    """取 (api_key, model)：优先 qzone 段自带，其次复用 config.json 顶层的 DeepSeek 配置。"""
    key = str(cfg.get("deepseek_api_key") or "")
    model = str(cfg.get("deepseek_model") or "")
    if not key or not model:
        try:
            with open(group_archive.CONFIG_FILE, "r", encoding="utf-8") as handle:
                root = json.load(handle) or {}
            key = key or str(root.get("deepseek_api_key") or "")
            model = model or str(root.get("deepseek_model") or "")
        except Exception:
            pass
    return key, (model or "deepseek-flash")


def build_draft(date_str, cfg):
    """产出稿件：挑中的原文按行拼接，**不做改写**（排版要求：不同文案换行即可）。"""
    text_limit = int(cfg.get("text_pool_size") or DEFAULT_TEXT_POOL)
    image_limit = int(cfg.get("image_pool_size") or DEFAULT_IMAGE_POOL)
    candidate_days = int(cfg.get("candidate_days") or DEFAULT_CANDIDATE_DAYS)
    candidates = collect_candidates(date_str, text_limit, image_limit, candidate_days)
    empty = {"caption": "", "images": [], "selected": [], "score": 0.0,
             "candidates": candidates}
    if not candidates:
        return dict(empty, reason="当天没有通过规则筛选的候选")

    api_key, model = api_credentials(cfg)
    if not api_key:
        return dict(empty, reason="未配置 DeepSeek API key")

    picked = pick_candidates(candidates, api_key, model,
                             str(cfg.get("reasoning_effort") or DEFAULT_REASONING_EFFORT), cfg)
    if not picked:
        return dict(empty, reason="模型判定没有值得发布的内容（宁缺毋滥）")

    # 限制图片条数，避免表情包把正文挤掉
    max_picked_images = int(cfg.get("max_picked_images") or DEFAULT_MAX_PICKED_IMAGES)
    limited = []
    image_items = 0
    for item in picked:
        if item.get("_kind") == "image":
            if image_items >= max_picked_images:
                continue
            image_items += 1
        limited.append(item)
    picked = limited

    texts = []
    images = []
    max_images = int(cfg.get("max_images") or 3)
    for item in picked:
        text = str(item.get("text") or "").strip()
        if text and text != "[图片]":
            texts.append(text)
        for img in item.get("_images") or []:
            local = img.get("local")
            if local and os.path.exists(local) and local not in images:
                if len(images) < max_images:
                    images.append(local)
    caption = "\n".join(texts)
    if not caption and not images:
        return dict(empty, reason="选中内容为空")

    selected = [item["_no"] for item in picked]
    return {"caption": caption, "images": images, "selected": selected,
            "score": float(len(picked)), "reason": "模型挑选编号 {}".format(selected),
            "candidates": candidates}

def compose_content(caption, cfg):
    signature = str(cfg.get("signature") or DEFAULT_SIGNATURE).strip()
    return "{}\n\n{}".format(caption.strip(), signature).strip()


def _file_url(path):
    return "file://" + os.path.abspath(path).replace("\\", "/")


# ---------- 发布 ----------

def publish(date_str, slot, draft, cfg, dry_run=False):
    """发表一条说说。返回结果 dict。"""
    result = {"date": date_str, "slot": slot, "ok": False, "tid": "",
              "caption": draft.get("caption", ""), "images": draft.get("images") or [],
              "score": draft.get("score", 0), "reason": draft.get("reason", ""),
              "dry_run": bool(dry_run), "error": ""}
    if not draft.get("caption") and not draft.get("images"):
        result["error"] = "empty_caption"
        return result
    if dry_run:
        result["ok"] = True
        result["error"] = "dry_run"
        return result

    service = QzoneService(base_url=cfg.get("api_base") or None)
    content = compose_content(draft["caption"], cfg)
    images = [_file_url(p) for p in (draft.get("images") or []) if os.path.exists(p)]
    ugc_right = int(cfg.get("ugc_right") or UGC_RIGHT_PRIVATE)

    for attempt in range(1, MAX_PUBLISH_RETRY + 1):
        resp = service.send_msg(content, images=images, ugc_right=ugc_right)
        if is_ok(resp):
            result["ok"] = True
            # 实测 send_qzone_msg 会直接返回 tid（文档写的 data:null 与实际不符），
            # 拿不到时再用列表接口回捞兜底。
            data = resp.get("data") or {}
            result["tid"] = str(data.get("tid") or "") or service.latest_tid()
            log("发布成功 slot={} tid={} images={}".format(slot, result["tid"], len(images)))
            break
        result["error"] = "retcode={} message={}".format(resp.get("retcode"), resp.get("message"))
        log("发布失败（第 {} 次）: {}".format(attempt, result["error"]))
        time.sleep(20 * attempt)

    if result["ok"]:
        published = _read_json(os.path.join(QZONE_DIR, "published.json"), [])
        if not isinstance(published, list):
            published = []
        published.append({"date": date_str, "slot": slot, "tid": result["tid"],
                          "caption": draft["caption"], "images": images,
                          "score": result["score"], "at": datetime.now().isoformat(timespec="seconds")})
        _write_json(os.path.join(QZONE_DIR, "published.json"), published[-200:])
    return result


def notify_admin(base_service, text, images=None):
    """把稿件/结果私聊发给管理员（bot 自己），可附带图片。失败静默。"""
    if base_service is None:
        return False
    try:
        admin = group_archive.bot_qq()
        if not admin:
            return False
        chain = base_service.message_chain_make(text)
        for path in (images or []):
            if path and os.path.exists(path):
                base_service.message_chain_add_image(chain, _file_url(path))
        base_service.sendmeassage_friend(admin, chain)
        return True
    except Exception as exc:
        log("私聊通知失败: {}".format(exc))
        return False


def status_text():
    """一行行汇总当前说说功能的运行状态（供 说说.状态 指令与排障使用）。"""
    cfg = load_config()
    state = load_state()
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        today_records = sum(1 for _ in group_archive.iter_records(today))
    except Exception:
        today_records = 0
    total_records = 0
    if os.path.isdir(group_archive.ARCHIVE_DIR):
        for name in os.listdir(group_archive.ARCHIVE_DIR):
            if name.endswith(".jsonl"):
                try:
                    with open(os.path.join(group_archive.ARCHIVE_DIR, name),
                              encoding="utf-8") as handle:
                        total_records += sum(1 for line in handle if line.strip())
                except OSError:
                    pass
    published = (state.get("published") or {})
    last = ""
    for key in sorted(published):
        last = "{} -> tid {}".format(key, published[key].get("tid") or "?")
    return (
        "【说说状态】\n"
        "开关：{} | 模式：{}\n"
        "素材群：{} 个\n"
        "今日归档：{} 条 | 累计归档：{} 条\n"
        "发布时间：{}\n"
        "可见范围：{}（64=仅自己可见）\n"
        "最近发布：{}".format(
            "开" if cfg.get("enable") else "关",
            cfg.get("mode") or "auto",
            len(group_archive.source_groups()),
            today_records, total_records,
            "、".join(str(t) for t in (cfg.get("post_times") or [])) or "未设置",
            cfg.get("ugc_right"),
            last or "无",
        )
    )


def _receipt_groups(cfg):
    out = []
    for gid in (cfg.get("receipt_groups") or []):
        try:
            out.append(int(gid))
        except (TypeError, ValueError):
            continue
    return out


def send_receipt(base_service, cfg, result):
    """在配置的回执群里播报一句；receipt_groups 为空则什么都不做。"""
    if base_service is None:
        return
    groups = _receipt_groups(cfg)
    if not groups:
        return
    if result.get("ok"):
        text = "今天的说说已经发出去啦，去空间看看～"
    else:
        text = ""
    if not text:
        return
    for group_id in groups:
        try:
            base_service.sendmessage_group(group_id, base_service.message_chain_make(text))
        except Exception as exc:
            log("回执发送失败 group={}: {}".format(group_id, exc))


def run_once(slot, base_service=None, force=False):
    """跑一轮：选材 -> 整合 -> （全自动）发布。返回结果 dict。"""
    cfg = load_config()
    if not cfg.get("enable") and not force:
        return {"ok": False, "error": "disabled"}
    date_str = datetime.now().strftime("%Y-%m-%d")

    try:
        draft = build_draft(date_str, cfg)
    except Exception as exc:
        log("选材/整合异常: {}".format(exc))
        return {"ok": False, "error": "build_failed: {}".format(exc)}

    os.makedirs(CANDIDATE_DIR, exist_ok=True)
    _write_json(os.path.join(CANDIDATE_DIR, "{}.json".format(date_str)),
                {"date": date_str, "slot": slot, "draft": draft,
                 "candidates": draft.get("candidates") or []})

    # 图片稿同样算有效稿：模型只挑图时 caption 为空但 images 有内容
    if not draft.get("caption") and not draft.get("images"):
        log("本轮不出稿: {}".format(draft.get("reason")))
        return {"ok": False, "error": "no_draft", "reason": draft.get("reason")}

    mode = str(cfg.get("mode") or "auto").lower()
    if mode == "review" and not force:
        _write_json(PENDING_FILE, {"date": date_str, "slot": slot, "draft": draft,
                                   "created_at": datetime.now().isoformat(timespec="seconds")})
        notify_admin(base_service,
                     "【说说待审】{} 稿件如下：\n\n{}\n\n（图片 {} 张）\n回复「说说.发布」发表，"
                     "回复「说说.丢弃」取消。".format(
                         slot, compose_content(draft.get("caption") or "", cfg),
                         len([p for p in (draft.get("images") or []) if os.path.exists(p)])),
                     images=draft.get("images"))
        log("半自动模式：已把稿件发到管理员私聊待审")
        return {"ok": False, "error": "pending_review",
                "caption": draft.get("caption") or ""}

    result = publish(date_str, slot, draft, cfg, dry_run=bool(cfg.get("dry_run")))
    if result.get("ok"):
        state = load_state()
        published = state.setdefault("published", {})
        published["{}#{}".format(date_str, slot)] = {
            "tid": result.get("tid", ""), "at": datetime.now().isoformat(timespec="seconds")}
        save_state(state)
        if not result.get("dry_run"):
            send_receipt(base_service, cfg, result)
    return result


def publish_pending(base_service=None):
    """半自动模式下，管理员确认后发表待审稿件。"""
    pending = _read_json(PENDING_FILE, {})
    draft = (pending or {}).get("draft") or {}
    if not draft.get("caption"):
        return {"ok": False, "error": "no_pending"}
    cfg = load_config()
    result = publish(pending.get("date") or datetime.now().strftime("%Y-%m-%d"),
                     pending.get("slot") or "manual", draft, cfg, dry_run=bool(cfg.get("dry_run")))
    if result.get("ok"):
        state = load_state()
        published = state.setdefault("published", {})
        published["{}#{}".format(result["date"], result["slot"])] = {
            "tid": result.get("tid", ""), "at": datetime.now().isoformat(timespec="seconds")}
        save_state(state)
        try:
            os.remove(PENDING_FILE)
        except OSError:
            pass
        if not result.get("dry_run"):
            send_receipt(base_service, cfg, result)
    return result


def preview(base_service=None):
    """只出稿不发布，把稿件（含图片）私聊给管理员。"""
    cfg = load_config()
    date_str = datetime.now().strftime("%Y-%m-%d")
    draft = build_draft(date_str, cfg)
    images = [p for p in (draft.get("images") or []) if os.path.exists(p)]
    if draft.get("caption") or images:
        content = compose_content(draft.get("caption") or "", cfg)
    else:
        content = "（本轮无稿）"
    text = ("【说说预览】{}\n\n{}\n\n选中的候选编号：{}\n图片 {} 张\n{}".format(
        date_str, content, draft.get("selected") or [], len(images),
        draft.get("reason") or ""))
    notify_admin(base_service, text, images=images)
    return draft


# ---------- 定时调度 ----------

def _parse_hhmm(value):
    try:
        hour, minute = str(value).split(":")
        return int(hour), int(minute)
    except (ValueError, AttributeError):
        return None


def _monthly_cleanup(state, cfg):
    current = datetime.now().strftime("%Y-%m")
    if state.get("last_image_clean") == current:
        return
    keep_days = int((cfg.get("archive") or {}).get("image_keep_days") or 31)
    removed = group_archive.cleanup_images(keep_days=keep_days)
    state["last_image_clean"] = current
    save_state(state)
    log("每月图片清理完成：清理 {} 个日期目录（保留 {} 天）".format(removed, keep_days))


def _daily_award(state, base_service=None):
    global _award_running
    cfg = load_config()
    award_cfg = cfg.get("daily_award") or {}
    if not award_cfg.get("enable"):
        return
    now = datetime.now()
    target = _parse_hhmm(award_cfg.get("time") or "08:05")
    if not target:
        return
    if (now.hour, now.minute) < target:
        return
    today = now.strftime("%Y-%m-%d")
    if state.get("award_done") == today:
        return
    with _award_lock:
        if _award_running:
            return
        _award_running = True

    count = int(award_cfg.get("count") or 3)
    max_attempts = int(award_cfg.get("max_attempts") or 6)
    ip_daily_limit = int(award_cfg.get("ip_daily_limit") or 3)
    debug_accounts = [str(a) for a in (award_cfg.get("debug_accounts") or [])]

    def _worker():
        global _award_running
        try:
            from services import xiangbao_service
            result = xiangbao_service.daily_random_award(
                count=count, max_attempts=max_attempts,
                ip_daily_limit=ip_daily_limit,
                priority_accounts=debug_accounts)
            log("每日签到完成: picked={} stats={} error={}".format(
                result.get("picked"), result.get("stats"), result.get("error")))
            report = result.get("report_text") or ""
            if report:
                sent = notify_admin(base_service, report)
                log("每日签到报告私聊 bot: {}".format("成功" if sent else "失败"))
        except Exception as exc:
            log("每日签到异常: {}".format(exc))
        finally:
            with _award_lock:
                _award_running = False
            try:
                latest = load_state()
                latest["award_done"] = today
                save_state(latest)
            except Exception as exc:
                log("每日签到状态落盘失败: {}".format(exc))

    threading.Thread(target=_worker, daemon=True, name="xiangbao-daily-award").start()
    log("每日签到已触发（目标 {} 个号，最多尝试 {} 个，IP 上限 {} 次，调试优先 {}）".format(
        count, max_attempts, ip_daily_limit, debug_accounts or "无"))


def _due_slots(state, cfg):
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    published = state.get("published") or {}
    due = []
    for slot in (cfg.get("post_times") or []):
        parsed = _parse_hhmm(slot)
        if not parsed:
            continue
        key = "{}#{}".format(today, slot)
        if key in published or str(slot) in (state.get("skipped") or {}).get(today, []):
            continue
        if (state.get("attempts") or {}).get(key, 0) >= MAX_SLOT_ATTEMPTS:
            continue
        slot_time = now.replace(hour=parsed[0], minute=parsed[1], second=0, microsecond=0)
        if slot_time <= now <= slot_time + timedelta(minutes=POST_WINDOW_MINUTES):
            due.append(str(slot))
        elif now > slot_time + timedelta(minutes=POST_WINDOW_MINUTES):
            skipped = state.setdefault("skipped", {}).setdefault(today, [])
            skipped.append(str(slot))
            save_state(state)
            log("错过发布窗口，已跳过 slot={}".format(slot))
    return due


def _tick(base_service):
    cfg = load_config()
    state = load_state()
    _monthly_cleanup(state, cfg)
    _daily_award(state, base_service)
    if not cfg.get("enable"):
        return
    for slot in _due_slots(state, cfg):
        log("到达发布时间 slot={}".format(slot))
        result = run_once(slot, base_service=base_service)
        if result.get("ok") or result.get("error") == "pending_review":
            continue
        # 失败必须计数，否则同一个时段会在窗口内每 30 秒重试一次（实测刷了 10 次）
        state = load_state()
        today = datetime.now().strftime("%Y-%m-%d")
        key = "{}#{}".format(today, slot)
        attempts = state.setdefault("attempts", {})
        attempts[key] = attempts.get(key, 0) + 1
        reasons = state.setdefault("fail_reasons", {})
        reasons[key] = str(result.get("reason") or result.get("error") or "")[:150]
        if attempts[key] >= MAX_SLOT_ATTEMPTS:
            state.setdefault("skipped", {}).setdefault(today, []).append(slot)
            log("slot={} 已尝试 {} 次仍未成功，今天不再重试（原因：{}）".format(
                slot, attempts[key], reasons[key]))
        save_state(state)


def _loop(base_service):
    log("说说调度线程已启动")
    while True:
        try:
            _tick(base_service)
        except Exception as exc:
            log("调度循环异常: {}".format(exc))
        time.sleep(30)


def start_scheduler(base_service=None, logger=None):
    """启动后台调度线程（幂等）。"""
    global _started
    if _started:
        return
    _started = True
    thread = threading.Thread(target=_loop, args=(base_service,), daemon=True,
                              name="qzone-scheduler")
    thread.start()
    return thread
