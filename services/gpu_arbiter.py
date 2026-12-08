# -*- coding: utf-8 -*-
"""GPU 执行层（2026-10-13 重写：只做「拿锁 / 放锁 / 服务探活与启停」）。

策略（优先级、显存准入、等待）全部在 services/gpu_scheduler.py，本文件不参与决策。

后端：
    ComfyUI     127.0.0.1:8188  生图 / 图生图 / 视频（唯一生图后端）
    GPT-SoVITS  127.0.0.1:9880  语音合成

与旧版的差别（用户反馈「看不懂、存在感低」的部分已删除）：
    - 删除「空闲 2 小时静默卸载」：改为配置项 idle_unload_minutes，卸载时打日志。
    - 删除 Fooocus 的启停/卸载分支。
"""
import os
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

import requests

from services import gpu_scheduler

SOVITS_BASE = "http://127.0.0.1:9880"
SOVITS_ROOT = ""
RVC_API = "http://127.0.0.1:8000"


def _sovits_root():
    try:
        return str(gpu_scheduler.cfg().get("sovits_root") or SOVITS_ROOT)
    except Exception:
        return SOVITS_ROOT


def _sovits_bat():
    return os.path.join(_sovits_root(), "go_api_v2.bat")

_lock = threading.Lock()
_last_active = {"draw": 0.0, "voice": 0.0}
_busy = {"draw": 0, "voice": 0}
_watchdog_started = False
_rvc_lifecycle_lock = threading.Lock()
_rvc_proc = None


def _rvc_api():
    try:
        return str(gpu_scheduler.cfg().get("rvc_api") or RVC_API).rstrip("/")
    except Exception:
        return RVC_API


def _rvc_root():
    try:
        return str(gpu_scheduler.cfg().get("rvc_root") or "")
    except Exception:
        return ""


def _rvc_launcher():
    try:
        return str(gpu_scheduler.cfg().get("rvc_launcher")
                   or os.path.join(_rvc_root(), "run_api.bat"))
    except Exception:
        return os.path.join(_rvc_root(), "run_api.bat")


def _rvc_port():
    try:
        return int(urlsplit(_rvc_api()).port or 8000)
    except Exception:
        return 8000


# --------------------------------------------------------------------------
# 端口探活
# --------------------------------------------------------------------------
def _port_open(port, host="127.0.0.1", timeout=1.0):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))
        s.close()
        return True
    except Exception:
        return False


def comfy_port():
    try:
        return int(gpu_scheduler.cfg()["comfy_api"].rsplit(":", 1)[-1])
    except Exception:
        return 8188


def comfy_alive():
    return _port_open(comfy_port())


def sovits_alive():
    return _port_open(9880)


def rvc_alive():
    try:
        resp = requests.get(_rvc_api() + "/health", timeout=2)
        return resp.status_code == 200
    except Exception:
        return False


def _pids_on_port(port):
    pids = set()
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                             capture_output=True, text=True, timeout=15).stdout
        for line in out.splitlines():
            if (":%d" % int(port)) in line and "LISTENING" in line.upper():
                parts = line.split()
                if parts:
                    pids.add(parts[-1])
    except Exception:
        pass
    return pids


def start_rvc(stop_flag=None):
    """启动 RVC API；产物输出到日志文件，避免阻塞 bot 控制台。"""
    global _rvc_proc
    with _rvc_lifecycle_lock:
        if rvc_alive():
            return True
        launcher = os.path.normpath(_rvc_launcher())
        root = os.path.normpath(_rvc_root())
        if not os.path.isfile(launcher):
            gpu_scheduler.log_event("rvc_start_failed", reason="launcher missing",
                                    path=launcher)
            return False
        log_path = os.path.join(gpu_scheduler.ROOT, "data", "log", "rvc_api.log")
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            logf = open(log_path, "ab")
            _rvc_proc = subprocess.Popen(
                ["cmd", "/c", launcher], cwd=root,
                stdin=subprocess.DEVNULL, stdout=logf,
                stderr=subprocess.STDOUT,
                creationflags=0x00000008 | 0x00000200)
            logf.close()
        except Exception as exc:
            gpu_scheduler.log_event("rvc_start_failed", reason=repr(exc))
            return False
    limit = int(gpu_scheduler.cfg().get("rvc_start_timeout_sec") or 240)
    t0 = time.time()
    while time.time() - t0 < limit:
        if stop_flag is not None and stop_flag.is_set():
            gpu_scheduler.log_event("rvc_start_aborted", reason="stopped")
            return False
        if rvc_alive():
            gpu_scheduler.log_event("rvc_started", sec=round(time.time() - t0, 1))
            return True
        time.sleep(1)
    gpu_scheduler.log_event("rvc_start_failed", reason="timeout", sec=limit)
    return False


def stop_rvc():
    """停止 RVC API；优先请求 /shutdown，失败则按端口/子进程 taskkill。"""
    global _rvc_proc
    with _rvc_lifecycle_lock:
        if not _port_open(_rvc_port()):
            if _rvc_proc is not None and _rvc_proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(_rvc_proc.pid)],
                                   capture_output=True, text=True, timeout=10)
                except Exception:
                    pass
            _rvc_proc = None
            return True
        shutdown_ok = False
        try:
            resp = requests.post(_rvc_api() + "/shutdown", timeout=3)
            shutdown_ok = resp.status_code == 200
        except Exception:
            pass
        if shutdown_ok:
            for _ in range(20):
                if not _port_open(_rvc_port()):
                    _rvc_proc = None
                    gpu_scheduler.log_event("rvc_stopped", forced=False)
                    return True
                time.sleep(0.5)
        for pid in _pids_on_port(_rvc_port()):
            try:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                               capture_output=True, text=True, timeout=10)
            except Exception:
                pass
        if _rvc_proc is not None and _rvc_proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(_rvc_proc.pid)],
                               capture_output=True, text=True, timeout=10)
            except Exception:
                pass
        _rvc_proc = None
        ok = not _port_open(_rvc_port())
        gpu_scheduler.log_event("rvc_stopped", forced=ok)
        return ok


def begin_voice_session():
    gpu_scheduler.LOCK.set_voice_session(True)
    gpu_scheduler.log_event("voice_session_begin")


def voice_session_active():
    return gpu_scheduler.LOCK.voice_session_active()


def end_voice_session(stop=True):
    if stop:
        stop_rvc()
    gpu_scheduler.LOCK.set_voice_session(False)
    gpu_scheduler.log_event("voice_session_end")


# --------------------------------------------------------------------------
# busy 计数（由调用方在任务前后维护）
# --------------------------------------------------------------------------
def mark_busy(kind):
    with _lock:
        _busy[kind] = _busy.get(kind, 0) + 1
        _last_active[kind] = time.time()


def mark_idle(kind):
    with _lock:
        _busy[kind] = max(0, _busy.get(kind, 0) - 1)
        _last_active[kind] = time.time()


def is_busy(kind):
    with _lock:
        return _busy.get(kind, 0) > 0


# --------------------------------------------------------------------------
# 串行锁：全部委托给 scheduler 的优先级锁
# --------------------------------------------------------------------------
def acquire_gpu(kind, wait=True, timeout=None):
    """拿 GPU 串行锁（语音优先于生图）。wait=False 时非阻塞。"""
    if not wait:
        got = gpu_scheduler.LOCK.acquire(kind, timeout=0.001)
    else:
        got = gpu_scheduler.LOCK.acquire(kind, timeout=timeout)
    if got:
        gpu_scheduler.log_event("lock_acquired", kind=kind)
    return got


def release_gpu():
    gpu_scheduler.LOCK.release()
    gpu_scheduler.log_event("lock_released")


# --------------------------------------------------------------------------
# ComfyUI 生命周期
# --------------------------------------------------------------------------
def start_comfy():
    bat = gpu_scheduler.cfg()["comfy_launcher"]
    bat = os.path.normpath(bat)
    if not os.path.isfile(bat):
        gpu_scheduler.log_event("comfy_start_failed", reason="launcher missing", path=bat)
        return False
    # 关键：必须与 bot 进程解耦（DETACHED_PROCESS），否则 bot 退出/重启时会把
    # ComfyUI 一起带走；输出重定向到日志文件而不是新控制台。
    log_path = os.path.join(gpu_scheduler.ROOT, "data", "log", "comfy_stderr.log")
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        logf = open(log_path, "ab")
        subprocess.Popen(["cmd", "/c", bat], cwd=os.path.dirname(bat),
                         stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                         creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_PROCESS_GROUP
    except Exception as e:
        gpu_scheduler.log_event("comfy_start_failed", reason=repr(e))
        return False
    limit = int(gpu_scheduler.cfg()["comfy_start_timeout_sec"])
    t0 = time.time()
    while time.time() - t0 < limit:
        if comfy_alive():
            gpu_scheduler.log_event("comfy_started", sec=round(time.time() - t0, 1))
            return True
        time.sleep(1)
    gpu_scheduler.log_event("comfy_start_failed", reason="timeout", sec=limit)
    return False


def ensure_comfy(wait_peer=None):
    """生图前调用：先让语音任务做完，再确保 ComfyUI 就绪。"""
    if voice_session_active():
        gpu_scheduler.log_event("ensure_comfy_deferred_voice_session")
        return False
    _ensure_watchdog()
    with _lock:
        _last_active["draw"] = time.time()
    if sovits_alive():
        wait_peer_idle("voice", wait_peer)
        stop_sovits()
    if rvc_alive():
        stop_rvc()
    if not comfy_alive():
        start_comfy()
    return comfy_alive()


def unload_comfy():
    """让 ComfyUI 释放显存（模型留在磁盘缓存，不清空内存缓存）。"""
    try:
        r = requests.post(gpu_scheduler.cfg()["comfy_api"] + "/free",
                          json={"unload_models": True, "free_memory": True}, timeout=30)
        gpu_scheduler.log_event("comfy_unloaded", status=r.status_code)
        return r.status_code == 200
    except Exception as e:
        gpu_scheduler.log_event("comfy_unload_failed", reason=repr(e))
        return False


# --------------------------------------------------------------------------
# GPT-SoVITS 生命周期
# --------------------------------------------------------------------------
def stop_sovits():
    try:
        requests.get(SOVITS_BASE + "/control", params={"command": "exit"}, timeout=5)
    except Exception:
        pass
    for _ in range(10):
        if not sovits_alive():
            gpu_scheduler.log_event("sovits_stopped")
            return True
        time.sleep(0.5)
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                             capture_output=True, text=True, timeout=15).stdout
        for line in out.splitlines():
            if ":9880" in line and "LISTENING" in line:
                pid = line.split()[-1]
                subprocess.run(["taskkill", "/F", "/PID", pid],
                               capture_output=True, text=True, timeout=10)
    except Exception:
        pass
    ok = not sovits_alive()
    gpu_scheduler.log_event("sovits_stopped", forced=ok)
    return ok


def start_sovits():
    bat = _sovits_bat()
    root = _sovits_root()
    if not os.path.isfile(bat):
        gpu_scheduler.log_event("sovits_start_failed", reason="bat missing", path=bat)
        return False
    try:
        subprocess.Popen(["cmd", "/c", bat], cwd=root,
                         creationflags=0x00000010)
    except Exception as e:
        gpu_scheduler.log_event("sovits_start_failed", reason=repr(e))
        return False
    limit = int(gpu_scheduler.cfg()["sovits_start_timeout_sec"])
    t0 = time.time()
    while time.time() - t0 < limit:
        if sovits_alive():
            gpu_scheduler.log_event("sovits_started", sec=round(time.time() - t0, 1))
            return True
        time.sleep(1)
    return False


def wait_peer_idle(kind, timeout=None):
    """等待对端 busy 归零；超时返回 False（不再强等，避免无限阻塞）。"""
    limit = 600 if timeout is None else float(timeout)
    deadline = time.time() + limit
    while time.time() < deadline:
        if not is_busy(kind):
            return True
        time.sleep(1)
    return not is_busy(kind)


def _wait_voice_session_end():
    last_log = 0.0
    while voice_session_active():
        now = time.time()
        if now - last_log >= 30:
            gpu_scheduler.log_event("wait_voice_session", target="sovits")
            last_log = now
        time.sleep(1)


def ensure_sovits(wait_peer=None):
    """语音合成前调用：先等变声会话和生图结束，再确保 9880 就绪。"""
    _ensure_watchdog()
    with _lock:
        _last_active["voice"] = time.time()
    _wait_voice_session_end()
    if rvc_alive():
        stop_rvc()
    if comfy_alive():
        wait_peer_idle("draw", wait_peer)
        unload_comfy()
    if not sovits_alive():
        start_sovits()
    return sovits_alive()


def ensure_rvc(stop_flag=None, wait_peer=None):
    """变声会话启动：与 Comfy/SoVITS 互斥，并按显存准入规则等待。"""
    _ensure_watchdog()
    with _lock:
        _last_active["voice"] = time.time()
    if not acquire_gpu("voice", wait=True):
        return False
    try:
        if not wait_peer_idle("draw", wait_peer):
            gpu_scheduler.log_event("rvc_start_failed", reason="draw_busy_timeout")
            return False
        if comfy_alive():
            unload_comfy()
        if sovits_alive():
            stop_sovits()
        if not rvc_alive():
            needed = int(gpu_scheduler.cfg().get("rvc_vram_min_free_mb") or 1800)
            if comfy_alive():
                if not gpu_scheduler.wait_vram(
                        task_id="rvc-start", kind="voice", needed_mb=needed,
                        stop_flag=stop_flag, backend_alive=False,
                        backend="rvc", foreign_busy=False):
                    gpu_scheduler.log_event("rvc_start_aborted", reason="stopped")
                    return False
            if not start_rvc(stop_flag):
                return False
        if stop_flag is not None and stop_flag.is_set():
            stop_rvc()
            return False
        return rvc_alive()
    finally:
        release_gpu()


# --------------------------------------------------------------------------
# 空闲看门狗（保留，但行为显式且写日志）
# --------------------------------------------------------------------------
def _watchdog():
    while True:
        time.sleep(60)
        now = time.time()
        with _lock:
            d = now - _last_active["draw"]
            v = now - _last_active["voice"]
            draw_busy = _busy["draw"] > 0
            voice_busy = _busy["voice"] > 0
        idle_min = int(gpu_scheduler.cfg()["idle_unload_minutes"]) * 60
        rvc_idle_min = int(gpu_scheduler.cfg().get("rvc_idle_unload_minutes") or 0) * 60
        if idle_min <= 0 and rvc_idle_min <= 0:
            continue
        if idle_min > 0 and comfy_alive() and d > idle_min and not draw_busy:
            gpu_scheduler.log_event("idle_unload", target="comfy",
                                    idle_min=round(d / 60, 1))
            unload_comfy()
            with _lock:
                _last_active["draw"] = now
        if idle_min > 0 and sovits_alive() and v > idle_min and not voice_busy:
            gpu_scheduler.log_event("idle_unload", target="sovits",
                                    idle_min=round(v / 60, 1))
            stop_sovits()
            with _lock:
                _last_active["voice"] = now
        if (rvc_idle_min > 0 and rvc_alive() and not voice_session_active()
                and not voice_busy and v > rvc_idle_min):
            gpu_scheduler.log_event("idle_unload", target="rvc",
                                    idle_min=round(v / 60, 1))
            stop_rvc()
            with _lock:
                _last_active["voice"] = now


def _ensure_watchdog():
    global _watchdog_started
    if not _watchdog_started:
        _watchdog_started = True
        threading.Thread(target=_watchdog, daemon=True, name="gpu-watchdog").start()
