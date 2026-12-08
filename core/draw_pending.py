# -*- coding: utf-8 -*-
"""「等待参考图」会话（2026-10-13 新增，目标：图生图/图生视频完整链路）。

场景：
    用户发 `画.动.让角色挥手`（**没带图**）
      → 注册一个等待会话，回执「请把参考图发过来（N 秒内）」
      → 用户随后单独发一张图 → 会话被消费，任务真正入队
      → 超时未收到图 → 回执「等待参考图超时，已取消」

按「会话目标」区分：群聊按群号、私聊按 QQ 号；同一目标后发起的会话覆盖前一个。
"""
import threading
import time

TTL_DEFAULT = 120          # 等待参考图秒数
REMIND_DEFAULT = 60        # 中途提醒一次（0 = 不提醒）

_lock = threading.Lock()
_sessions = {}
_watchdog_started = False


def _key(is_group, target_id):
    return ("group" if is_group else "private", int(target_id))


def register(b_s, is_group, target_id, payload, ttl_sec=None, remind_sec=None,
             logger=None):
    """登记一个等待参考图的会话。返回本次生效的 TTL（秒）。"""
    ttl = int(ttl_sec or TTL_DEFAULT)
    sess = {
        "b_s": b_s,
        "is_group": bool(is_group),
        "target_id": int(target_id),
        "created": time.time(),
        "ttl": ttl,
        "remind_sec": int(REMIND_DEFAULT if remind_sec is None else remind_sec),
        "reminded": False,
        "payload": payload or {},
        "logger": logger,
    }
    with _lock:
        _sessions[_key(is_group, target_id)] = sess
    start_watchdog()
    return ttl


def get(is_group, target_id):
    with _lock:
        return _sessions.get(_key(is_group, target_id))


def pop(is_group, target_id):
    with _lock:
        return _sessions.pop(_key(is_group, target_id), None)


def consume(is_group, target_id, data):
    """消息带图且存在等待会话时，弹出并返回该会话；否则返回 None（无副作用）。"""
    if not has_image(data):
        return None
    return pop(is_group, target_id)


def cancel(is_group, target_id):
    return pop(is_group, target_id) is not None


def has_image(data):
    """消息里是否带图片。"""
    try:
        for seg in (data or {}).get("message") or []:
            if isinstance(seg, dict) and seg.get("type") == "image":
                url = (seg.get("data") or {}).get("url") or ""
                if str(url).startswith("http"):
                    return True
    except Exception:
        pass
    return False


def first_image_url(data):
    try:
        for seg in (data or {}).get("message") or []:
            if isinstance(seg, dict) and seg.get("type") == "image":
                url = (seg.get("data") or {}).get("url") or ""
                if str(url).startswith("http"):
                    return str(url)
    except Exception:
        pass
    return None


def _send_text(sess, text):
    try:
        b_s = sess["b_s"]
        chain = b_s.message_chain_make(text)
        if sess["is_group"]:
            b_s.sendmessage_group(sess["target_id"], chain)
        else:
            b_s.sendmeassage_friend(sess["target_id"], chain)
    except Exception:
        pass


def _watchdog():
    while True:
        time.sleep(3)
        now = time.time()
        expired = []
        with _lock:
            for k, s in list(_sessions.items()):
                age = now - s["created"]
                if age > s["ttl"]:
                    expired.append(_sessions.pop(k))
                elif (s["remind_sec"] and not s["reminded"]
                      and age > s["remind_sec"]):
                    s["reminded"] = True
                    _send_text(s, "还在等你发参考图（剩余约 %d 秒）。"
                                  % max(0, int(s["ttl"] - age)))
        for s in expired:
            _send_text(s, "等待参考图超时（%d 秒），已取消本次生图。"
                          "想重来请再发一次指令并跟上图片。" % s["ttl"])
            try:
                logger = s.get("logger")
                if logger is not None:
                    logger.info("draw pending image timeout | target=%s"
                                % (s["target_id"],))
            except Exception:
                pass


def start_watchdog():
    global _watchdog_started
    if not _watchdog_started:
        _watchdog_started = True
        threading.Thread(target=_watchdog, daemon=True,
                         name="draw-pending-watchdog").start()
