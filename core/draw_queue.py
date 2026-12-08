# -*- coding: utf-8 -*-
"""落盘生图队列（2026-10-13 重写，对应目标 5）。

旧版问题（用户明确要求修掉）：
    1. 队列只在内存里 —— bot 一重启，排队的任务全丢；
    2. 显存不足时后端 `poll_timeout` 到点就判 timeout/error —— 用户看到的是失败，
       而不是「在排队」。

新版语义：
    状态机  pending -> waiting_vram -> running -> done | failed | expired | cancelled
    - `pending` / `waiting_vram` 都是**正常等待**，不判失败、不设超时；
    - 唯一的时间边界是「入队满 queue_max_age_hours（默认 24 小时）」→ expired；
    - 每个任务与每次状态变化都写 data/log/draw_queue.log（JSON line）；
    - 队列持久化在 data/draw_queue.json，重启后 pending 任务继续排队。
"""
import json
import os
import random
import string
import threading
import time

from services.draw_service import DrawService

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE_PATH = os.path.join(ROOT, "data", "draw_queue.json")
EMA_PATH = os.path.join(ROOT, "data", "draw_ema.json")
LOG_PATH = os.path.join(ROOT, "data", "log", "draw_queue.log")

# 没测过时的兜底估算：Speed(25 步) 单张约 60 秒（本机 4GB 可用显存实测量级）
DEFAULT_SEC_PER_IMAGE = 60.0
TERMINAL = ("done", "failed", "expired", "cancelled")

_log_lock = threading.Lock()


def log_event(**fields):
    try:
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        rec.update(fields)
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with _log_lock:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _new_id():
    ts = time.strftime("%Y%m%d-%H%M%S")
    rnd = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return "D%s-%s" % (ts, rnd)


def _load_ema():
    try:
        with open(EMA_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        out = {}
        for k, v in raw.items():
            parts = k.split("|")
            if len(parts) == 3:
                out[(parts[0], parts[1], int(parts[2]))] = float(v)
        return out
    except Exception:
        return {}


def _save_ema(d):
    try:
        raw = {}
        for k, v in d.items():
            raw["%s|%s|%d" % (k[0], k[1], k[2])] = round(v, 2)
        os.makedirs(os.path.dirname(EMA_PATH), exist_ok=True)
        with open(EMA_PATH, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


class DrawTask:
    __slots__ = ("local_id", "prompt", "negative_prompt", "image_number", "kwargs",
                 "result", "error", "created_at", "started_at", "finished_at",
                 "user_text", "is_group", "target_id", "est_sec", "style",
                 "status", "attempts", "stop_flag", "notified_wait", "prompt_meta")

    def __init__(self, local_id, prompt, negative_prompt="", image_number=1, **kwargs):
        self.local_id = local_id
        self.prompt = prompt
        self.negative_prompt = negative_prompt
        self.image_number = int(image_number)
        self.kwargs = kwargs
        self.result = None
        self.error = None
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.user_text = ""
        self.is_group = None
        self.target_id = None
        self.est_sec = None
        self.style = None
        self.status = "pending"
        self.attempts = 0
        self.stop_flag = threading.Event()
        self.notified_wait = False
        # 提示词链路留档：{"user_text","positive","negative","style","raw","model",...}
        self.prompt_meta = {}

    # ---- 耗时统计 ----
    def wait_seconds(self):
        if self.started_at is None:
            return 0.0
        return max(0.0, self.started_at - self.created_at)

    def gen_seconds(self):
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at else time.time()
        return max(0.0, end - self.started_at)

    def total_seconds(self):
        end = self.finished_at if self.finished_at else time.time()
        return max(0.0, end - self.created_at)

    def age_seconds(self):
        return max(0.0, time.time() - self.created_at)

    # ---- 持久化 ----
    def to_dict(self):
        return {
            "id": self.local_id, "status": self.status,
            "prompt": self.prompt, "negative": self.negative_prompt,
            "image_number": self.image_number, "kwargs": self.kwargs,
            "user_text": self.user_text, "is_group": self.is_group,
            "target_id": self.target_id, "style": self.style,
            "est_sec": self.est_sec, "attempts": self.attempts,
            "created_at": self.created_at,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "error": self.error,
            "images": (self.result or {}).get("images") or [],
            "prompt_meta": self.prompt_meta or {},
        }

    @classmethod
    def from_dict(cls, d):
        t = cls(d["id"], d.get("prompt", ""), d.get("negative", "") or "",
                d.get("image_number", 1), **(d.get("kwargs") or {}))
        t.user_text = d.get("user_text") or ""
        t.is_group = d.get("is_group")
        t.target_id = d.get("target_id")
        t.style = d.get("style")
        t.est_sec = d.get("est_sec")
        t.attempts = int(d.get("attempts") or 0)
        t.created_at = float(d.get("created_at") or time.time())
        t.started_at = d.get("started_at")
        t.finished_at = d.get("finished_at")
        t.status = d.get("status") or "pending"
        t.prompt_meta = d.get("prompt_meta") or {}
        return t


class DrawQueue:
    """全局串行生图队列（落盘 + 24 小时宽限）。"""

    def __init__(self, draw_service=None, interval_sec=3, callback=None,
                 persist_path=None, max_age_hours=24):
        self._svc = draw_service or DrawService()
        self._interval = float(interval_sec)
        self._callback = callback
        self._persist = persist_path or QUEUE_PATH
        self._max_age = float(max_age_hours)
        self._q = []
        self._history = []
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._worker = None
        self._running = False
        self._current = None
        self._ema = _load_ema()
        self._load()

    # ---------------- 持久化 ----------------
    def _load(self):
        try:
            with open(self._persist, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return
        except Exception as e:
            # 队列文件损坏（例如被两个进程同时写坏）时不能让队列静默起空：
            # 把坏文件挪到 .corrupt 备份留证，然后从空队列开始，并写一条日志。
            try:
                bad = "%s.corrupt_%s" % (self._persist,
                                         time.strftime("%Y%m%d_%H%M%S"))
                os.replace(self._persist, bad)
            except Exception:
                bad = None
            log_event(event="queue_file_corrupt", error=repr(e),
                      backup=os.path.basename(bad) if bad else None)
            return
        tasks = []
        for d in (raw.get("tasks") or []):
            try:
                t = DrawTask.from_dict(d)
            except Exception:
                continue
            if t.status in ("pending", "waiting_vram"):
                t.status = "pending"
                tasks.append(t)
            elif t.status == "running":
                # 上次进程被重启打断 —— 放回队列重排，不当作失败
                t.status = "pending"
                t.attempts += 1
                t.started_at = None
                tasks.append(t)
            else:
                self._history.append(t)
        self._q = sorted(tasks, key=lambda x: x.created_at)
        if self._q:
            log_event(event="queue_restored", count=len(self._q),
                      ids=[t.local_id for t in self._q][:10])

    def _save(self):
        try:
            with self._lock:
                snap = [t.to_dict() for t in self._q]
                if self._current is not None:
                    snap.append(self._current.to_dict())
                snap += [t.to_dict() for t in self._history[-50:]]
            os.makedirs(os.path.dirname(self._persist), exist_ok=True)
            # 临时文件名必须带 pid：bot 与临时脚本/多实例同时写时，
            # 共用同一个 .tmp 会互相覆盖，产出半截 JSON（已踩过）。
            tmp = "%s.%d.tmp" % (self._persist, os.getpid())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"tasks": snap, "saved_at": time.time()}, f,
                          ensure_ascii=False, indent=1)
            os.replace(tmp, self._persist)
        except Exception:
            pass

    # ---------------- 生命周期 ----------------
    def set_callback(self, cb):
        self._callback = cb

    def start(self):
        with self._lock:
            if self._running:
                return
            self._running = True
            self._worker = threading.Thread(target=self._run, name="draw-queue",
                                            daemon=True)
            self._worker.start()

    # ---------------- 入队 / 查询 ----------------
    def new_task(self, prompt, negative_prompt="", image_number=1, **kwargs):
        return DrawTask(_new_id(), prompt, negative_prompt, image_number, **kwargs)

    def submit(self, task):
        with self._lock:
            self._q.append(task)
            self._q.sort(key=lambda x: x.created_at)
            pos = [t.local_id for t in self._q].index(task.local_id) + 1
            self._cv.notify()
        if not self._running:
            self.start()
        log_event(event="enqueue", task_id=task.local_id, pos=pos,
                  model=task.kwargs.get("model"), images=task.image_number,
                  user_text=task.user_text)
        self._save()
        return task.local_id, pos

    def enqueue(self, prompt, negative_prompt="", image_number=1, **kwargs):
        return self.submit(self.new_task(prompt, negative_prompt, image_number,
                                         **kwargs))

    def status(self):
        with self._lock:
            waiting = len(self._q)
            busy = 1 if self._current is not None else 0
            cur = self._current.local_id if self._current else None
            cur_status = self._current.status if self._current else None
            return {"waiting": waiting, "busy": busy, "current_id": cur,
                    "current_status": cur_status,
                    "avg_gen_sec": self._avg_gen()}

    def _avg_gen(self):
        vals = [t.gen_seconds() for t in self._history if t.status == "done"]
        return round(sum(vals) / len(vals), 1) if vals else None

    def list_tasks(self, limit=10):
        with self._lock:
            rows = []
            if self._current is not None:
                rows.append(self._current)
            rows += list(self._q)
            out = []
            for t in rows[:int(limit)]:
                out.append({"id": t.local_id, "status": t.status,
                            "age_min": round(t.age_seconds() / 60.0, 1),
                            "user_text": t.user_text, "model": t.kwargs.get("model"),
                            "is_group": t.is_group, "target_id": t.target_id})
            return out

    def find(self, local_id):
        with self._lock:
            if self._current is not None and self._current.local_id == local_id:
                return self._current
            for t in self._q:
                if t.local_id == local_id:
                    return t
            for t in self._history:
                if t.local_id == local_id:
                    return t
        return None

    def cancel(self, local_id):
        """取消排队中的任务；正在跑的置停止标志。返回 'removed'|'stopping'|None。"""
        removed = None
        with self._lock:
            for i, t in enumerate(self._q):
                if t.local_id == local_id:
                    t.status = "cancelled"
                    t.finished_at = time.time()
                    self._history.append(self._q.pop(i))
                    self._cv.notify()
                    removed = "removed"
                    break
            if self._current is not None and self._current.local_id == local_id:
                self._current.stop_flag.set()
                removed = "stopping"
        if removed == "removed":
            # _save() 会自己拿同一把锁，必须在锁外调用，否则死锁
            log_event(event="cancel", task_id=local_id, where="queue")
            self._save()
        elif removed == "stopping":
            log_event(event="cancel", task_id=local_id, where="running")
        return removed

    # ---------------- 估算 ----------------
    def estimate_wait(self, ahead, performance, image_number, busy, model=None):
        key = (model, performance, int(image_number))
        with self._lock:
            ema = self._ema.get(key)
        per_task = ema if ema else DEFAULT_SEC_PER_IMAGE * max(1, int(image_number))
        wait = 0.0
        if busy:
            wait += per_task
        wait += per_task * max(0, ahead)
        wait += self._interval * (ahead + (1 if busy else 0))
        return int(round(wait)), int(round(wait + per_task))

    # ---------------- 主循环 ----------------
    def _expire_stale(self):
        """把入队超过 max_age 的任务标为 expired 并回调（这是唯一的过期边界）。"""
        expired = []
        now = time.time()
        with self._lock:
            keep = []
            for t in self._q:
                if now - t.created_at > self._max_age * 3600:
                    t.status = "expired"
                    t.error = "排队超过 %.0f 小时仍未开始" % self._max_age
                    t.finished_at = now
                    expired.append(t)
                else:
                    keep.append(t)
            self._q = keep
            for t in expired:
                self._history.append(t)
        for t in expired:
            log_event(event="expired", task_id=t.local_id,
                      age_hours=round(t.age_seconds() / 3600.0, 2))
            self._fire(t)
        if expired:
            self._save()
        return expired

    def _acquire_gpu(self, task):
        """等待显存 + 拿串行锁 + 确保后端就绪。返回 True=可以生成。"""
        from services import gpu_arbiter, gpu_scheduler
        while True:
            if task.stop_flag.is_set():
                return False
            alive = gpu_arbiter.comfy_alive()
            if gpu_arbiter.voice_session_active():
                task.status = "waiting_voice_session"
                time.sleep(2)
                continue
            try:
                foreign = (gpu_arbiter.sovits_alive()
                           or gpu_arbiter.rvc_alive())
            except Exception:
                foreign = False
            if alive and not gpu_scheduler.wait_vram(
                    task_id=task.local_id, kind="draw",
                    stop_flag=task.stop_flag,
                    backend_alive=True,
                    backend="comfy",
                    foreign_busy=foreign,
                    free_backend=gpu_arbiter.unload_comfy):
                return False
            if not gpu_arbiter.acquire_gpu("draw", wait=True, timeout=600):
                gpu_scheduler.log_event("lock_timeout", task_id=task.local_id)
                continue
            try:
                gpu_arbiter.mark_busy("draw")
                if not gpu_arbiter.ensure_comfy():
                    gpu_arbiter.mark_idle("draw")
                    gpu_arbiter.release_gpu()
                    if gpu_arbiter.voice_session_active():
                        gpu_scheduler.log_event(
                            "draw_wait_voice_session", task_id=task.local_id)
                        task.status = "waiting_voice_session"
                        continue
                    gpu_scheduler.log_event("ensure_comfy_failed",
                                            task_id=task.local_id)
                    return False
                return True
            except Exception as e:
                gpu_arbiter.mark_idle("draw")
                gpu_arbiter.release_gpu()
                gpu_scheduler.log_event("acquire_error", task_id=task.local_id,
                                        reason=repr(e))
                return False

    def _release_gpu(self):
        try:
            from services import gpu_arbiter
            gpu_arbiter.mark_idle("draw")
            gpu_arbiter.release_gpu()
        except Exception:
            pass

    def _fire(self, task):
        try:
            if self._callback:
                self._callback(task)
        except Exception:
            pass

    def _run(self):
        while True:
            task = None
            while task is None:
                with self._cv:
                    if not self._q:
                        self._cv.wait(30)
                    if self._q:
                        task = self._q.pop(0)
                        self._current = task
                        task.status = "waiting_vram"
                if task is None:
                    # 空闲时做一次过期清理；必须在 cv 锁外调用（_save/_expire 都要拿锁）
                    self._expire_stale()
            log_event(event="dequeue", task_id=task.local_id,
                      model=task.kwargs.get("model"))
            self._save()
            held = False
            try:
                task.attempts += 1
                held = self._acquire_gpu(task)
                if not held:
                    task.status = "failed"
                    task.error = task.error or "GPU 或后端不可用 / 已取消"
                    task.result = {"status": "failed", "images": []}
                else:
                    task.status = "running"
                    task.started_at = task.started_at or time.time()
                    self._save()
                    res = self._svc.generate(
                        task.prompt, task.negative_prompt,
                        image_number=task.image_number, stop_flag=task.stop_flag,
                        **task.kwargs)
                    task.result = res
                    st = (res or {}).get("status")
                    imgs = (res or {}).get("images") or []
                    if st == "done" and imgs:
                        task.status = "done"
                    elif st == "aborted":
                        task.status = "cancelled"
                    else:
                        task.status = "failed"
                        task.error = (res or {}).get("error") or st
            except Exception as e:
                task.error = repr(e)
                task.result = {"status": "failed", "images": [], "error": repr(e)}
                task.status = "failed"
                log_event(event="exception", task_id=task.local_id, reason=repr(e))
            finally:
                if held:
                    self._release_gpu()
                task.finished_at = time.time()
                if task.status not in TERMINAL:
                    task.status = "failed"
                self._record_ema(task)
                with self._lock:
                    self._history.append(task)
                    if len(self._history) > 200:
                        del self._history[0:len(self._history) - 200]
                    self._current = None
                log_event(event="finish", task_id=task.local_id, status=task.status,
                          gen_sec=round(task.gen_seconds(), 1),
                          wait_sec=round(task.wait_seconds(), 1),
                          images=len((task.result or {}).get("images") or []),
                          error=task.error)
                self._save()
            self._fire(task)
            time.sleep(self._interval)

    def _record_ema(self, task):
        try:
            g = task.gen_seconds()
            if g <= 0 or task.status != "done":
                return
            key = (task.kwargs.get("model"), task.kwargs.get("performance"),
                   int(task.image_number))
            with self._lock:
                old = self._ema.get(key)
                self._ema[key] = g if old is None else old * 0.7 + g * 0.3
                _save_ema(self._ema)
        except Exception:
            pass
