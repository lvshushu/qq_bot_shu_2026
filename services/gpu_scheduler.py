# -*- coding: utf-8 -*-
"""GPU 调度层（2026-10-13 生图升级重写）。

设计目标：把「谁先谁后、显存够不够、要不要等」这件事从 gpu_arbiter 里抽出来，
变成一页纸能看完、日志能看懂的独立策略层。

职责边界：
    gpu_scheduler（本文件）  策略：优先级、显存准入、等待、事件日志、状态快照
    gpu_arbiter              执行：拿锁/放锁/服务探活与启停

规则（刻意保持简单）：
    1. 优先级：语音 > 生图；同级 FIFO。
    2. 准入：放行前读一次真实显存；可用显存低于 vram_min_free_mb 就等，
       每 vram_wait_poll_sec 秒重试并写一行日志。等待不是错误，也不会超时失败。
    3. 串行：任一时刻只有一个 GPU 任务在跑。
    4. 可观测：所有事件写 data/log/gpu_scheduler.log（JSON line），status() 供指令查询。
"""
import json
import os
import subprocess
import threading
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_PATH = os.path.join(ROOT, "data", "log", "gpu_scheduler.log")
CONFIG_PATH = os.path.join(ROOT, "data", "config.json")

_log_lock = threading.Lock()
_cfg_cache = {"t": 0.0, "v": None}
_recent = []
_recent_lock = threading.Lock()
MAX_RECENT = 50


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
DEFAULTS = {
    "vram_budget_mb": 4023,        # 本机实测可用显存基线（目标 7）
    "vram_min_free_mb": 1500,      # 低于此值视为显存不足（但后端自占时可直接放行）
    "vram_hard_min_mb": 400,       # 绝对下限：低于它会先请求后端释放显存再重试
    "vram_wait_poll_sec": 15,
    "queue_max_age_hours": 24,
    "idle_unload_minutes": 120,
    "rvc_start_timeout_sec": 240,
    "rvc_model_load_timeout_sec": 180,
    "rvc_vram_min_free_mb": 1800,
    "rvc_idle_unload_minutes": 0,
}


def cfg():
    """读 data/gpu 配置；10 秒缓存，避免每条日志都读盘。"""
    now = time.time()
    if _cfg_cache["v"] is not None and now - _cfg_cache["t"] < 10:
        return _cfg_cache["v"]
    out = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        g = raw.get("gpu") or {}
        for k in DEFAULTS:
            if k in g:
                try:
                    out[k] = int(g[k])
                except Exception:
                    pass
        out["comfy_api"] = str(g.get("comfy_api") or "http://127.0.0.1:8188").rstrip("/")
        out["comfy_launcher"] = str(g.get("comfy_launcher") or "")
        out["sovits_root"] = str(g.get("sovits_root") or "")
        out["rvc_api"] = str(g.get("rvc_api") or "http://127.0.0.1:8000").rstrip("/")
        out["rvc_root"] = str(g.get("rvc_root") or "")
        out["rvc_launcher"] = str(g.get("rvc_launcher") or "")
        out["comfy_start_timeout_sec"] = int(g.get("comfy_start_timeout_sec") or 300)
        out["sovits_start_timeout_sec"] = int(g.get("sovits_start_timeout_sec") or 180)
    except Exception:
        out.setdefault("comfy_api", "http://127.0.0.1:8188")
        out.setdefault("comfy_launcher", "")
        out.setdefault("sovits_root", "")
        out.setdefault("rvc_api", "http://127.0.0.1:8000")
        out.setdefault("rvc_root", "")
        out.setdefault("rvc_launcher", "")
        out.setdefault("comfy_start_timeout_sec", 300)
        out.setdefault("sovits_start_timeout_sec", 180)
    _cfg_cache["t"] = now
    _cfg_cache["v"] = out
    return out


# --------------------------------------------------------------------------
# 事件日志（JSON line，永不抛异常）
# --------------------------------------------------------------------------
def log_event(event, **fields):
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event}
    rec.update(fields)
    with _recent_lock:
        _recent.append(rec)
        if len(_recent) > MAX_RECENT:
            del _recent[0:len(_recent) - MAX_RECENT]
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with _log_lock:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def recent(n=5):
    with _recent_lock:
        return list(_recent[-int(n):])


# --------------------------------------------------------------------------
# 显存读数
# --------------------------------------------------------------------------
def vram():
    """返回 (free_mb, total_mb)。读取失败返回 (None, None)，调用方按「未知」处理。

    优先问后端（ComfyUI /system_stats 的 vram_free 就是 torch 的
    `cuda.mem_get_info()` 视角）。**必须这样**：本机是 WDDM，
    `nvidia-smi` 报的"空闲显存"只反映桌面程序占用的专用显存，
    而 CUDA 实际可用内存往往大得多（实测 nvidia-smi 887MB / torch 视角 5.0GB）。
    拿 nvidia-smi 的数字当准入线会导致队列长期空等 —— 用户看到的就是「指令没反应」。
    """
    try:
        api = cfg().get("comfy_api") or "http://127.0.0.1:8188"
        r = requests.get(api.rstrip("/") + "/system_stats", timeout=5)
        d = (r.json().get("devices") or [{}])[0]
        free = int(d.get("vram_free") or 0) // 1048576
        total = int(d.get("vram_total") or 0) // 1048576
        if free > 0 and total > 0:
            return free, total
    except Exception:
        pass
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15)
        line = (out.stdout or "").strip().splitlines()[0]
        free_s, total_s = [x.strip() for x in line.split(",")[:2]]
        return int(free_s), int(total_s)
    except Exception:
        return None, None


def wait_vram(task_id="", kind="draw", needed_mb=None, poll_sec=None, stop_flag=None,
              backend_alive=False, backend="comfy", foreign_busy=False,
              free_backend=None):
    """阻塞直到可用显存 >= needed_mb。返回 True=放行，False=被 stop_flag 中止。

    这里**不设超时**：显存不足属于「排队」，不是错误。等待过程每轮写一条日志。

    准入规则（按顺序）：
        1. 可用显存 >= needed_mb            -> 放行
        2. 后端活着、且没有别的 GPU 服务在抢（foreign_busy=False）
                                            -> 放行（显存是后端自己的，它自己会腾）
        3. 兜底：可用显存 < hard_min 时请求后端释放一次显存再重试
        4. 其余情况才等待（例如语音服务正在占着 GPU）

    第 2 条是 2026-10-14 补的：桌面程序把 6GB 显存吃掉大半时系统可用显存可能长期
    低于门槛，但那些显存归 ComfyUI 自己管；旧规则会在这里死等 5 分钟以上，
    用户看到的就是「指令发了没反应」。
    """
    c = cfg()
    needed = int(needed_mb if needed_mb is not None else c["vram_min_free_mb"])
    hard = int(c.get("vram_hard_min_mb", 400))
    poll = int(poll_sec or c["vram_wait_poll_sec"])
    waited = 0
    rescued = False
    while True:
        if stop_flag is not None and stop_flag.is_set():
            log_event("vram_wait_aborted", task_id=task_id, kind=kind, waited_sec=waited)
            return False
        free, total = vram()
        if free is None:
            log_event("vram_probe_failed", task_id=task_id, kind=kind)
            time.sleep(poll)
            waited += poll
            continue
        if free >= needed:
            if waited:
                log_event("vram_ready", task_id=task_id, kind=kind,
                          free_mb=free, total_mb=total, needed_mb=needed,
                          waited_sec=waited)
            return True
        if backend_alive and not foreign_busy:
            log_event("vram_ok_backend_managed", task_id=task_id, kind=kind,
                      backend=backend, free_mb=free, total_mb=total,
                      needed_mb=needed, waited_sec=waited, foreign_busy=False)
            return True
        if backend_alive and not rescued and free < hard and free_backend:
            rescued = True
            log_event("vram_rescue_free", task_id=task_id, kind=kind,
                      backend=backend, free_mb=free, hard_min_mb=hard)
            try:
                free_backend()
            except Exception:
                pass
            time.sleep(5)
            waited += 5
            continue
        log_event("vram_waiting", task_id=task_id, kind=kind,
                  backend_alive=bool(backend_alive), foreign_busy=bool(foreign_busy),
                  hard_min_mb=hard,
                  free_mb=free, total_mb=total, needed_mb=needed, waited_sec=waited)
        time.sleep(poll)
        waited += poll


# --------------------------------------------------------------------------
# 优先级串行锁
# --------------------------------------------------------------------------
class PriorityLock:
    """单资源串行锁，语音优先于生图；同级 FIFO。"""

    def __init__(self):
        self._cv = threading.Condition()
        self._holder = None
        self._waiting = {"voice": 0, "draw": 0}
        self._voice_session = False

    def set_voice_session(self, active):
        """变声会话租约：会话期间生图不得拿锁，避免反复启停 RVC。"""
        with self._cv:
            self._voice_session = bool(active)
            self._cv.notify_all()

    def voice_session_active(self):
        with self._cv:
            return self._voice_session

    def acquire(self, kind, timeout=None):
        deadline = None if timeout is None else time.time() + float(timeout)
        with self._cv:
            self._waiting[kind] = self._waiting.get(kind, 0) + 1
            try:
                while True:
                    if self._holder is None:
                        # 生图给语音让路：有语音在等，或变声会话租约生效时不抢锁
                        if (kind != "draw" or
                                (self._waiting.get("voice", 0) == 0 and
                                 not self._voice_session)):
                            self._holder = kind
                            return True
                    if deadline is not None and time.time() > deadline:
                        return False
                    self._cv.wait(0.5)
            finally:
                self._waiting[kind] = max(0, self._waiting.get(kind, 0) - 1)

    def release(self):
        with self._cv:
            self._holder = None
            self._cv.notify_all()

    def owner(self):
        with self._cv:
            return self._holder

    def snapshot(self):
        with self._cv:
            return {"owner": self._holder, "waiting_voice": self._waiting.get("voice", 0),
                    "waiting_draw": self._waiting.get("draw", 0),
                    "voice_session": self._voice_session}


LOCK = PriorityLock()


def status():
    free, total = vram()
    c = cfg()
    return {
        "vram_free_mb": free,
        "vram_total_mb": total,
        "vram_budget_mb": c["vram_budget_mb"],
        "vram_min_free_mb": c["vram_min_free_mb"],
        "lock": LOCK.snapshot(),
        "recent": recent(5),
    }
