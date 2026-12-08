# -*- coding: utf-8 -*-
"""群消息归档 —— 为「说说」功能提供当天的素材来源。

职责
    * 只归档配置里列出的素材群（data/config.json -> qzone.source_groups）；
    * 每条消息追加一行 JSON 到 data/qzone/archive/<日期>.jsonl（永久保留）；
    * QQ 图片 URL 有时效性，归档时立刻在后台线程下载到 data/qzone/images/<日期>/。

纪律
    * archive_group_message() 永不抛异常，失败只写一行 stderr，绝不阻断消息处理；
    * 图片下载在独立线程里做，不阻塞消息主流程。
"""
import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime

try:
    import requests
except Exception:  # pragma: no cover - requests 是项目既有依赖
    requests = None

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_DIR = os.path.join(PROJECT_ROOT, "data", "qzone", "archive")
IMAGE_DIR = os.path.join(PROJECT_ROOT, "data", "qzone", "images")
CONFIG_FILE = os.path.join(PROJECT_ROOT, "data", "config.json")

_write_lock = threading.Lock()
_cfg_lock = threading.Lock()
_cfg_cache = {"ts": 0.0, "cfg": None}
_CFG_TTL = 30.0
_MAX_IMAGE_BYTES = 10 * 1024 * 1024

# 消息段 -> 可读文本（归档与历史导入共用，避免 raw_message 里的 CQ 码干扰筛选）
SEGMENT_LABELS = {
    "image": "[图片]", "face": "[表情]", "record": "[语音]", "video": "[视频]",
    "reply": "[回复]", "forward": "[合并转发]", "json": "[卡片]", "xml": "[卡片]",
    "file": "[文件]", "mface": "[表情]", "bface": "[表情]", "sface": "[表情]",
    "poke": "[戳一戳]", "music": "[音乐]", "dice": "[骰子]", "rps": "[猜拳]",
}


def _log(message):
    print("[group_archive] {}".format(message), file=sys.stderr)


def render_message(msg):
    """把 OneBot 消息段数组渲染成可读文本。

    不直接用 raw_message：它会带上 ``[CQ:image,url=http://...]`` 这类 CQ 码，
    既让文本不可读，也会被下游的「含链接」规则误杀。
    """
    parts = []
    segments = msg.get("message")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            kind = seg.get("type")
            data = seg.get("data") or {}
            if kind == "text":
                parts.append(str(data.get("text") or ""))
            elif kind == "at":
                target = str(data.get("qq") or "")
                parts.append("@全体成员" if target == "all" else "@" + target)
            elif kind in SEGMENT_LABELS:
                parts.append(SEGMENT_LABELS[kind])
            else:
                parts.append("[{}]".format(kind))
    text = "".join(parts).strip()
    if not text:
        text = str(msg.get("raw_message") or "").strip()
    return text


def load_qzone_config(force=False):
    """读取 data/config.json 的 qzone 段（30 秒缓存，避免每条消息都读盘）。"""
    now = time.time()
    with _cfg_lock:
        if not force and _cfg_cache["cfg"] is not None and (now - _cfg_cache["ts"]) < _CFG_TTL:
            return _cfg_cache["cfg"]
    cfg = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
            cfg = (json.load(handle) or {}).get("qzone") or {}
    except Exception as exc:
        _log("读取 config.json 失败: {}".format(exc))
        cfg = {}
    with _cfg_lock:
        _cfg_cache["cfg"] = cfg
        _cfg_cache["ts"] = now
    return cfg


def invalidate_config_cache():
    with _cfg_lock:
        _cfg_cache["cfg"] = None
        _cfg_cache["ts"] = 0.0


def source_groups():
    """返回素材群号集合（int）。"""
    out = set()
    for gid in (load_qzone_config().get("source_groups") or []):
        try:
            out.add(int(gid))
        except (TypeError, ValueError):
            continue
    return out


def bot_qq():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
            return int((json.load(handle) or {}).get("bot_qq", 0))
    except Exception:
        return 0


def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _ext_from_url(url):
    path = str(url).split("?")[0]
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
        return ext
    return ".jpg"


def _download_image(url, dest, timeout=20):
    """下载单张图片到 dest；已存在则跳过。失败只记日志，返回 False。"""
    if os.path.exists(dest):
        return True
    if requests is None:
        return False
    tmp = dest + ".part"
    try:
        resp = requests.get(url, timeout=timeout, stream=True)
        if resp.status_code != 200:
            _log("图片下载失败 HTTP {}: {}".format(resp.status_code, str(url)[:80]))
            return False
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        size = 0
        too_big = False
        with open(tmp, "wb") as handle:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                size += len(chunk)
                if size > _MAX_IMAGE_BYTES:
                    too_big = True
                    break
                handle.write(chunk)
        if too_big:
            _log("图片超过 10MB 已丢弃: {}".format(str(url)[:80]))
            os.remove(tmp)
            return False
        os.replace(tmp, dest)
        return True
    except Exception as exc:
        _log("图片下载异常 {}: {}".format(type(exc).__name__, exc))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


FORWARD_CACHE = os.path.join(os.path.dirname(ARCHIVE_DIR), "forward_cache.json")
_forward_lock = threading.RLock()
_forward_mem = {"ts": 0.0, "data": None}


def _load_forward_cache():
    now = time.time()
    with _forward_lock:
        cached = _forward_mem["data"]
        if cached is not None and now - _forward_mem["ts"] < 30:
            return cached
    data = {}
    try:
        with open(FORWARD_CACHE, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
            if isinstance(loaded, dict):
                data = loaded
    except Exception:
        data = {}
    with _forward_lock:
        _forward_mem["data"] = data
        _forward_mem["ts"] = now
    return data


def _save_forward_cache(data):
    with _forward_lock:
        _forward_mem["data"] = data
        _forward_mem["ts"] = time.time()
    try:
        os.makedirs(os.path.dirname(FORWARD_CACHE), exist_ok=True)
        tmp = FORWARD_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp, FORWARD_CACHE)
    except OSError:
        pass


def extract_forwards(data):
    """取出消息里合并转发段的 id 列表。"""
    out = []
    for seg in (data.get("message") or []):
        if not isinstance(seg, dict) or seg.get("type") != "forward":
            continue
        seg_data = seg.get("data") or {}
        fid = seg_data.get("id") or seg_data.get("message_id")
        if fid:
            out.append(str(fid))
    return out


def api_base():
    try:
        return str(load_qzone_config().get("api_base") or "http://127.0.0.1:3000").rstrip("/")
    except Exception:
        return "http://127.0.0.1:3000"


def fetch_forward_text(forward_id, timeout=20):
    """拉取合并转发内部文本，渲染成「昵称: 内容」多行；失败返回空串。

    转发里经常藏着质量最高的文案（段子、语录），不读出来等于白白丢掉。
    """
    if requests is None:
        return ""
    try:
        resp = requests.post(api_base() + "/get_forward_msg",
                             json={"id": str(forward_id)}, timeout=timeout)
        body = resp.json()
    except Exception:
        return ""
    if not isinstance(body, dict) or body.get("retcode") != 0:
        return ""
    nodes = (body.get("data") or {}).get("messages") or []
    lines = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        sender = node.get("sender") or {}
        name = sender.get("card") or sender.get("nickname") or ""
        text = render_message(node)
        if text:
            lines.append("{}: {}".format(name, text) if name else text)
    return "\n".join(lines)[:600]


def _fetch_forwards_worker(ids):
    cache = _load_forward_cache()
    changed = False
    for fid in ids:
        if str(fid) in cache:
            continue
        cache[str(fid)] = fetch_forward_text(fid)
        changed = True
    if changed:
        _save_forward_cache(cache)


def enrich_text(record):
    """把合并转发的正文并进 text，供下游筛选使用。"""
    text = str(record.get("text") or "").strip()
    forwards = record.get("forwards") or []
    if not forwards:
        return text
    cache = _load_forward_cache()
    parts = [cache.get(str(fid)) for fid in forwards]
    parts = [p for p in parts if p]
    if not parts:
        return text
    base = text.replace("[合并转发]", "").strip()
    merged = (base + "\n" + "\n".join(parts)).strip() if base else "\n".join(parts)
    return merged[:800]


def fetch_pending_forwards(days=2):
    """补齐最近 days 天归档里缺失的转发内容（写入 forward_cache.json）。"""
    cutoff = time.time() - days * 86400
    cache = _load_forward_cache()
    pending = []
    if os.path.isdir(ARCHIVE_DIR):
        for name in sorted(os.listdir(ARCHIVE_DIR)):
            if not name.endswith(".jsonl"):
                continue
            for record in iter_records(name[:-len(".jsonl")]):
                if (record.get("ts") or 0) < cutoff:
                    continue
                for fid in (record.get("forwards") or []):
                    if str(fid) not in cache and str(fid) not in pending:
                        pending.append(str(fid))
    stats = {"total": len(pending), "ok": 0, "failed": 0}
    for fid in pending:
        text = fetch_forward_text(fid)
        cache[fid] = text or ""
        if text:
            stats["ok"] += 1
        else:
            stats["failed"] += 1
    if pending:
        _save_forward_cache(cache)
    return stats

def extract_images(data, date_str):
    """从 OneBot 事件里抽图片段落，返回 [{url, local, md5}]（local 为绝对路径）。"""
    out = []
    segments = data.get("message")
    if not isinstance(segments, list):
        return out
    for seg in segments:
        if not isinstance(seg, dict) or seg.get("type") != "image":
            continue
        seg_data = seg.get("data") or {}
        url = seg_data.get("url") or ""
        if not str(url).startswith("http"):
            continue
        digest = _md5(url)
        local = os.path.join(IMAGE_DIR, date_str, digest + _ext_from_url(url))
        # summary 是协议端给的图片语义标签：[动画表情]=表情包，[图片]=普通图片
        out.append({"url": url, "local": local, "md5": digest,
                    "summary": str(seg_data.get("summary") or ""),
                    "sub_type": seg_data.get("sub_type")})
    return out


def _download_batch(images):
    for img in images:
        _download_image(img["url"], img["local"])


def archive_group_message(data, base_service=None):
    """归档一条群消息。返回 True 表示已写入；**永不抛异常**。"""
    try:
        cfg = load_qzone_config()
        if not cfg.get("enable"):
            return False
        group_id = int(data.get("group_id") or 0)
        if group_id not in source_groups():
            return False
        user_id = int(data.get("user_id") or 0)
        if user_id and user_id == bot_qq():
            return False

        now = time.time()
        date_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        text = render_message(data)
        images = extract_images(data, date_str)
        forwards = extract_forwards(data)
        if not text and not images and not forwards:
            return False

        sender = data.get("sender") or {}
        record = {
            "ts": int(now),
            "time": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
            "date": date_str,
            "group_id": group_id,
            "user_id": user_id,
            "message_id": data.get("message_id"),
            "sender_name": sender.get("card") or sender.get("nickname") or "",
            "text": text,
            "images": images,
            "forwards": forwards,
        }

        path = os.path.join(ARCHIVE_DIR, date_str + ".jsonl")
        with _write_lock:
            os.makedirs(ARCHIVE_DIR, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        pending = [img for img in images if not os.path.exists(img["local"])]
        if pending:
            threading.Thread(target=_download_batch, args=(pending,), daemon=True,
                             name="qzone-image-dl").start()
        if forwards:
            threading.Thread(target=_fetch_forwards_worker, args=(forwards,), daemon=True,
                             name="qzone-forward-dl").start()
        return True
    except Exception as exc:
        _log("归档失败 {}: {}".format(type(exc).__name__, exc))
        return False


def iter_records(date_str):
    """按行迭代某天的归档记录；文件不存在时返回空迭代。"""
    path = os.path.join(ARCHIVE_DIR, date_str + ".jsonl")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def collect_missing_images(days=2):
    """扫描最近 days 天的归档，返回本地文件缺失的图片 [(url, local_path), ...]（已去重）。"""
    cutoff = time.time() - days * 86400
    pending = {}
    if not os.path.isdir(ARCHIVE_DIR):
        return []
    for name in sorted(os.listdir(ARCHIVE_DIR)):
        if not name.endswith(".jsonl"):
            continue
        for record in iter_records(name[:-len(".jsonl")]):
            if (record.get("ts") or 0) < cutoff:
                continue
            for img in (record.get("images") or []):
                url = img.get("url")
                local = img.get("local")
                if not url or not local or os.path.exists(local):
                    continue
                pending[local] = url
    # 返回 (url, local)；注意 pending 的键是 local，直接 items() 会解包反了
    return [(url, local) for local, url in pending.items()]


def download_missing_images(days=2, workers=8, on_progress=None):
    """把归档里缺失的本地图片补下载。返回统计 dict。

    历史消息的图片 URL 在本机实测仍然有效（10-07 的图可下载），因此回填归档后
    可以补图；个别失效的会跳过，不影响其它流程。
    """
    pending = collect_missing_images(days=days)
    stats = {"total": len(pending), "ok": 0, "failed": 0}
    if not pending:
        return stats

    from concurrent.futures import ThreadPoolExecutor
    done = [0]
    lock = threading.Lock()

    def _work(item):
        url, local = item
        ok = _download_image(url, local)
        with lock:
            done[0] += 1
            if ok:
                stats["ok"] += 1
            else:
                stats["failed"] += 1
            if on_progress and done[0] % 10 == 0:
                on_progress(done[0], stats["total"])
        return ok

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(_work, pending))
    return stats


def cleanup_images(keep_days=31):
    """清理超过 keep_days 天的图片本地副本（每月调用一次）。返回清理的目录数。"""
    if not os.path.isdir(IMAGE_DIR):
        return 0
    removed = 0
    deadline = time.time() - keep_days * 86400
    for name in sorted(os.listdir(IMAGE_DIR)):
        full = os.path.join(IMAGE_DIR, name)
        if not os.path.isdir(full):
            continue
        try:
            stamp = time.mktime(time.strptime(name, "%Y-%m-%d"))
        except ValueError:
            continue
        if stamp >= deadline:
            continue
        for root, _dirs, files in os.walk(full, topdown=False):
            for fname in files:
                try:
                    os.remove(os.path.join(root, fname))
                except OSError:
                    pass
            try:
                os.rmdir(root)
            except OSError:
                pass
        removed += 1
    return removed
