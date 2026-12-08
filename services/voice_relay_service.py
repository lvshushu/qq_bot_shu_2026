# -*- coding: utf-8 -*-
"""私聊语音 → RVC 变声 → 目标群 的会话服务。

约束：
    * 只接受 bot_qq 的私聊语音（自发私聊也走这条）；
    * 目标群必须先在本群发送 启用功能.变声转发；
    * RVC 生命周期与 GPU 调度全部委托 gpu_arbiter；
    * 任何失败都不把原声发到群里。
"""
import asyncio
import base64
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from collections import OrderedDict

import requests

from services import gpu_arbiter, gpu_scheduler
from services.rvc_client import RvcClient, RvcClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.path.join(ROOT, "data", "output", "rvc_tmp")
RVC_CONFIG_PATH = os.path.join(ROOT, "data", "rvc_config.json")
RVC_EXAMPLE_PATH = os.path.join(ROOT, "data", "rvc_config.example.json")
GROUP_CONFIG_PATH = os.path.join(ROOT, "data", "group", "config.json")
ALIAS_PATH = os.path.join(ROOT, "data", "group", "group_alias.json")
MAX_RAW_BYTES = 20 * 1024 * 1024

HELP_TEXT = """变声转发（仅 bot 主人）
1) 先在目标群发送：启用功能.变声转发
2) 私聊开启：变声.开始@代号 或 变声.开始.音色@代号
3) 直接发私聊语音，bot 会变声后发到目标群
4) 调整音高：变声.音高.10 / 变声.音高.-2
5) 结束：变声.结束
其它：变声.状态 / 变声.参数 / 变声.音色
代号管理：代号.名字@群号 / 删除代号.名字 / 代号列表"""


class VoiceRelayError(RuntimeError):
    pass


class GroupDisabledError(VoiceRelayError):
    pass


def _file_url(path):
    p = str(path)
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    return "file://" + os.path.abspath(p).replace("\\", "/")


class VoiceRelayService:
    def __init__(self, base_service, logger=None):
        self.b_s = base_service
        self.logger = logger
        self._session = None
        self._transition_lock = asyncio.Lock()
        self._seen = OrderedDict()
        self._hint_at = 0.0

    # ------------------------------------------------------------------
    # 配置与 profile
    # ------------------------------------------------------------------
    def _cfg(self):
        try:
            raw = self.b_s.read_data("data/config.json")
        except Exception:
            raw = {}
        cfg = dict(raw.get("rvc") or {})
        cfg.setdefault("default_profile", "南甜人")
        cfg.setdefault("max_voice_sec", 60)
        cfg.setdefault("max_voice_mb", 10)
        cfg.setdefault("queue_max", 8)
        cfg.setdefault("pitch_min", -12)
        cfg.setdefault("pitch_max", 12)
        cfg.setdefault("hint_when_idle", True)
        cfg.setdefault("hint_cooldown_sec", 600)
        cfg.setdefault("stop_wait_sec", 180)
        cfg.setdefault("infer_timeout_sec", 180)
        cfg.setdefault("control_timeout_sec", 180)
        cfg.setdefault("silk_decoder_root", "")
        cfg.setdefault("node_cmd", "node")
        return cfg

    def _profiles(self):
        try:
            raw = self.b_s.read_data("data/rvc_config.json")
        except Exception:
            try:
                raw = self.b_s.read_data("data/rvc_config.example.json")
            except Exception:
                raw = {}
        out = {}
        for name, item in (raw or {}).items():
            if str(name).startswith("_") or not isinstance(item, dict):
                continue
            profile = dict(item)
            model = str(profile.get("model") or "").strip()
            if not model:
                continue
            if not model.lower().endswith(".pth"):
                model += ".pth"
            profile["model"] = model
            profile.setdefault("f0_up_key", 0)
            profile.setdefault("f0_method", "rmvpe")
            profile.setdefault("index_file", "")
            profile.setdefault("index_rate", 0.5)
            profile.setdefault("resample_sr", 0)
            profile.setdefault("rms_mix_rate", 0.25)
            profile.setdefault("protect", 0.33)
            profile.setdefault("spk_id", 0)
            out[str(name)] = profile
        return out

    def _profile(self, name):
        profiles = self._profiles()
        if name not in profiles:
            raise VoiceRelayError(
                "未知音色: %s；可用音色: %s" % (name, "、".join(profiles) or "无"))
        return profiles[name]

    def _default_profile(self):
        cfg = self._cfg()
        profiles = self._profiles()
        name = str(cfg.get("default_profile") or "")
        if name in profiles:
            return name
        if profiles:
            return next(iter(profiles))
        raise VoiceRelayError("没有可用的 RVC 音色，请检查 data/rvc_config.json")

    def _rvc_weights_path(self, model):
        root = str(gpu_scheduler.cfg().get("rvc_root") or "")
        return os.path.join(root, "assets", "weights", model)

    def _client(self):
        cfg = self._cfg()
        api = (gpu_scheduler.cfg().get("rvc_api")
               or "http://127.0.0.1:8000")
        control_timeout = (
            cfg.get("control_timeout_sec")
            or gpu_scheduler.cfg().get("rvc_model_load_timeout_sec")
            or 180
        )
        return RvcClient(
            api,
            infer_timeout=int(cfg.get("infer_timeout_sec") or 180),
            control_timeout=int(control_timeout),
        )

    # ------------------------------------------------------------------
    # 群/代号
    # ------------------------------------------------------------------
    def _target_enabled(self, group_id):
        try:
            cfg = self.b_s.read_data("data/group/config.json")
        except Exception:
            cfg = {}
        values = (cfg.get("功能") or {}).get("变声转发") or []
        for value in values:
            try:
                if int(value) == int(group_id):
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _resolve_target(self, token):
        token = str(token or "").strip()
        if not token:
            raise VoiceRelayError("缺少目标群代号")
        if token.isdigit():
            return int(token), token
        try:
            aliases = self.b_s.read_data("data/group/group_alias.json")
        except Exception:
            aliases = {}
        value = aliases.get(token)
        if value is not None:
            try:
                return int(value), token
            except (TypeError, ValueError):
                pass
        names = [k for k in aliases if not str(k).startswith("_")]
        raise VoiceRelayError(
            "未知群代号: %s；当前代号: %s" % (token, "、".join(names) or "无"))

    def _group_has_bot(self, group_id):
        try:
            groups = self.b_s.get_group_list()
        except Exception as exc:
            if self.logger:
                self.logger.warning("获取群列表失败，跳过成员校验: %s" % exc)
            return True
        for item in groups or []:
            if isinstance(item, dict):
                gid = item.get("group_id")
            else:
                gid = item
            try:
                if int(gid) == int(group_id):
                    return True
            except (TypeError, ValueError):
                continue
        return False

    # ------------------------------------------------------------------
    # 指令入口
    # ------------------------------------------------------------------
    async def handle_command(self, data, user_id, bot_qq, raw_message,
                             raw_message_list):
        if int(user_id) != int(bot_qq):
            return False
        if not raw_message_list or raw_message_list[0] != "变声":
            return False
        sub = raw_message_list[1] if len(raw_message_list) > 1 else "帮助"
        try:
            if sub == "帮助" or sub == "help":
                await self._send_dm(user_id, HELP_TEXT)
            elif sub == "开始":
                rest = ".".join(raw_message_list[2:])
                await self._cmd_start(user_id, rest)
            elif sub.startswith("开始"):
                rest = sub[2:]
                if len(raw_message_list) > 2:
                    rest = ".".join([rest] + raw_message_list[2:])
                await self._cmd_start(user_id, rest)
            elif sub == "结束":
                await self._cmd_stop(user_id)
            elif sub == "状态":
                await self._send_dm(user_id, self._status_text())
            elif sub == "音色":
                await self._send_dm(user_id, self._profiles_text())
            elif sub == "参数":
                await self._send_dm(user_id, self._params_text())
            elif sub == "音高":
                await self._cmd_pitch(user_id, raw_message_list)
            else:
                await self._send_dm(user_id, "未知变声指令。\n" + HELP_TEXT)
        except VoiceRelayError as exc:
            await self._send_dm(user_id, "变声指令失败：%s" % exc)
        except Exception as exc:
            self._log_exception("变声指令异常", exc)
            await self._send_dm(user_id, "变声指令异常：%s" % exc)
        return True

    async def handle_record(self, data, user_id, bot_qq):
        if int(user_id) != int(bot_qq):
            return False
        segments = data.get("message")
        if not isinstance(segments, list):
            return False
        records = [s for s in segments
                   if isinstance(s, dict) and s.get("type") == "record"]
        if not records:
            return False

        session = self._session
        if session is None:
            await self._maybe_hint(user_id)
            return True
        if session.get("state") == "starting":
            await self._maybe_hint(user_id, "RVC 正在启动，请稍候")
            return True
        if session.get("state") != "ready":
            await self._maybe_hint(user_id, "变声会话正在结束，本条未处理")
            return True

        for index, seg in enumerate(records):
            seg_data = seg.get("data") or {}
            key = (data.get("message_id"), index)
            if key in self._seen:
                continue
            self._seen[key] = time.time()
            while len(self._seen) > 200:
                self._seen.popitem(last=False)
            item = {
                "file": seg_data.get("file"),
                "file_id": seg_data.get("file_id"),
                "message_id": data.get("message_id"),
            }
            try:
                session["queue"].put_nowait(item)
            except asyncio.QueueFull:
                await self._send_dm(
                    session["owner"],
                    "变声队列已满（%s 条），本条未接收" % session["queue"].maxsize)
        return True

    # ------------------------------------------------------------------
    # 会话控制
    # ------------------------------------------------------------------
    async def _cmd_start(self, owner, rest):
        async with self._transition_lock:
            if self._session is not None:
                state = self._session.get("state")
                raise VoiceRelayError("已有变声会话（%s），先发送 变声.结束" % state)
            rest = (rest or "").strip()
            if "@" not in rest:
                raise VoiceRelayError(
                    "用法：变声.开始@代号 或 变声.开始.音色@代号")
            profile_part, target_part = rest.rsplit("@", 1)
            profile_name = profile_part.strip() or self._default_profile()
            profile = self._profile(profile_name)
            target, alias = self._resolve_target(target_part)
            if not self._target_enabled(target):
                raise VoiceRelayError(
                    "目标群未启用变声转发。请先在目标群发送：启用功能.变声转发")
            if not await asyncio.to_thread(self._group_has_bot, target):
                raise VoiceRelayError("bot 不在目标群 %s 中" % target)
            model_path = self._rvc_weights_path(profile["model"])
            if not os.path.isfile(model_path):
                raise VoiceRelayError("RVC 模型不存在: %s" % model_path)

            cfg = self._cfg()
            stop_event = threading.Event()
            session = {
                "owner": int(owner),
                "target": int(target),
                "alias": alias,
                "profile_name": profile_name,
                "profile": profile,
                "pitch": int(profile.get("f0_up_key", 0)),
                "state": "starting",
                "started_at": time.time(),
                "forwarded": 0,
                "failures": 0,
                "last_error": "",
                "stop_event": stop_event,
                "queue": asyncio.Queue(maxsize=int(cfg.get("queue_max") or 8)),
                "worker": None,
                "start_task": None,
            }
            self._session = session
            gpu_arbiter.begin_voice_session()
            await self._send_dm(
                owner,
                "正在启动 RVC 并加载音色「%s」...\n目标群：%s（%s）"
                % (profile_name, alias, target))
            session["start_task"] = asyncio.create_task(
                self._start_session_async(session))

    async def _start_session_async(self, session):
        try:
            ok = await asyncio.to_thread(
                gpu_arbiter.ensure_rvc, session["stop_event"])
            if self._session is not session or session["stop_event"].is_set():
                if self._session is None:
                    await asyncio.to_thread(gpu_arbiter.end_voice_session, True)
                return
            if not ok:
                raise VoiceRelayError("RVC 启动失败，请查看 data/log/rvc_api.log")
            client = self._client()
            await asyncio.to_thread(client.health)
            names = await asyncio.to_thread(client.model_names)
            model = session["profile"]["model"]
            if model not in names:
                raise VoiceRelayError(
                    "RVC 模型列表中没有 %s；现有：%s" % (model, "、".join(names) or "无"))
            await asyncio.to_thread(client.load, model)
            if self._session is not session or session["stop_event"].is_set():
                return
            session["state"] = "ready"
            session["worker"] = asyncio.create_task(self._run_worker(session))
            await self._send_dm(
                session["owner"],
                "变声会话已开启\n目标群：%s（%s）\n音色：%s（%s）\n音高：%+d\n"
                "直接发私聊语音即可；发送 变声.结束 停止。"
                % (session["alias"], session["target"], session["profile_name"],
                   session["profile"]["model"], session["pitch"]))
        except Exception as exc:
            if self._session is session:
                self._session = None
                await asyncio.to_thread(gpu_arbiter.end_voice_session, True)
                await self._send_dm(
                    session["owner"], "变声会话启动失败：%s" % exc)
            self._log_exception("变声会话启动失败", exc)

    async def _cmd_stop(self, owner):
        async with self._transition_lock:
            session = self._session
            if session is None:
                await self._send_dm(owner, "当前没有变声会话")
                return
            if session.get("state") == "stopping":
                await self._send_dm(owner, "变声会话正在结束")
                return
            await self._stop_session(session, "用户结束")

    async def _stop_session(self, session, reason):
        if self._session is not session:
            return
        session["state"] = "stopping"
        session["stop_event"].set()
        dropped = 0
        queue = session.get("queue")
        if queue is not None:
            while True:
                try:
                    queue.get_nowait()
                    queue.task_done()
                    dropped += 1
                except asyncio.QueueEmpty:
                    break
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        worker = session.get("worker")
        if worker is not None and worker is not asyncio.current_task():
            try:
                await asyncio.wait_for(
                    worker, timeout=float(self._cfg().get("stop_wait_sec") or 180))
            except asyncio.TimeoutError:
                worker.cancel()
            except Exception:
                pass
        await asyncio.to_thread(gpu_arbiter.end_voice_session, True)
        if self._session is session:
            self._session = None
        await self._send_dm(
            session["owner"],
            "变声会话已结束（%s）\n已转发：%s 条；丢弃排队：%s 条"
            % (reason, session.get("forwarded", 0), dropped))

    # ------------------------------------------------------------------
    # 队列 worker
    # ------------------------------------------------------------------
    async def _run_worker(self, session):
        queue = session["queue"]
        while True:
            item = await queue.get()
            try:
                if item is None:
                    break
                if self._session is not session or session.get("state") != "ready":
                    continue
                await self._process_item(session, item)
                session["failures"] = 0
            except GroupDisabledError as exc:
                session["last_error"] = str(exc)
                await self._send_dm(session["owner"], "变声已停止：%s" % exc)
                await self._stop_session(session, str(exc))
                break
            except Exception as exc:
                session["failures"] += 1
                session["last_error"] = str(exc)
                self._log_exception("变声处理失败", exc)
                await self._send_dm(
                    session["owner"], "本条变声失败：%s" % exc)
                if session["failures"] >= 3:
                    await self._send_dm(
                        session["owner"], "连续 3 次变声失败，自动结束会话")
                    await self._stop_session(session, "连续失败")
                    break
            finally:
                queue.task_done()

    async def _process_item(self, session, item):
        if not self._target_enabled(session["target"]):
            raise GroupDisabledError(
                "目标群已移除 变声转发 白名单，请重新发送 启用功能.变声转发")
        wav_bytes = await asyncio.to_thread(self._fetch_voice_wav, item)
        self._validate_wav(wav_bytes)
        if self._session is not session or session.get("state") != "ready":
            return
        out_bytes = await asyncio.to_thread(
            self._infer_sync, session, wav_bytes)
        if self._session is not session or session.get("state") != "ready":
            return
        if not self._target_enabled(session["target"]):
            raise GroupDisabledError(
                "目标群已移除 变声转发 白名单，请重新发送 启用功能.变声转发")
        os.makedirs(TMP_DIR, exist_ok=True)
        out_path = os.path.join(TMP_DIR, uuid.uuid4().hex + ".wav")
        try:
            with open(out_path, "wb") as handle:
                handle.write(out_bytes)
            await asyncio.to_thread(
                self.b_s.send_group_record, session["target"],
                _file_url(out_path))
            session["forwarded"] += 1
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass

    def _infer_sync(self, session, wav_bytes):
        profile = session["profile"]
        gpu_arbiter.mark_busy("voice")
        held = False
        try:
            held = gpu_arbiter.acquire_gpu("voice", wait=True)
            if not held:
                raise VoiceRelayError("等待语音 GPU 锁失败")
            return self._client().infer(
                wav_bytes,
                model=profile["model"],
                f0_up_key=int(session["pitch"]),
                f0_method=profile.get("f0_method", "rmvpe"),
                index_file=profile.get("index_file", ""),
                index_rate=float(profile.get("index_rate", 0.5)),
                resample_sr=int(profile.get("resample_sr", 0)),
                rms_mix_rate=float(profile.get("rms_mix_rate", 0.25)),
                protect=float(profile.get("protect", 0.33)),
                spk_id=int(profile.get("spk_id", 0)),
            )
        finally:
            if held:
                gpu_arbiter.release_gpu()
            gpu_arbiter.mark_idle("voice")

    # ------------------------------------------------------------------
    # 取语音 / 解码 / 校验
    # ------------------------------------------------------------------
    def _fetch_voice_wav(self, item):
        candidates = []
        if item.get("file"):
            candidates.append(("file", item["file"]))
        if item.get("file_id"):
            candidates.append(("file_id", item["file_id"]))
        last_error = None
        for key, value in candidates:
            try:
                info = self.b_s.get_record(
                    **{key: value}, out_format="wav", timeout=60)
                wav_bytes = self._base64_wav(info.get("base64"))
                if wav_bytes:
                    return wav_bytes
            except Exception as exc:
                last_error = exc
        for key, value in candidates:
            if str(value).startswith(("http://", "https://")):
                raw = self._download_bytes(value)
                return self._raw_to_wav(raw)
            try:
                info = self.b_s.get_record(**{key: value}, timeout=30)
                url = info.get("url") or ""
                if url:
                    raw = self._download_bytes(url)
                    return self._raw_to_wav(raw)
            except Exception as exc:
                last_error = exc
        raise VoiceRelayError(
            "获取私聊语音失败: %s" % (last_error or "协议端未返回语音"))

    @staticmethod
    def _base64_wav(value):
        if not value:
            return None
        text = str(value)
        if "," in text and text.startswith("data:"):
            text = text.split(",", 1)[1]
        try:
            raw = base64.b64decode(text)
        except Exception:
            return None
        return raw if raw.startswith(b"RIFF") else None

    @staticmethod
    def _download_bytes(url):
        if not str(url).startswith(("http://", "https://")):
            raise VoiceRelayError("语音下载地址不是 http(s)")
        resp = requests.get(url, timeout=30, stream=True)
        if resp.status_code != 200:
            raise VoiceRelayError("语音下载失败 HTTP %s" % resp.status_code)
        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RAW_BYTES:
                raise VoiceRelayError("原始语音超过 20MB")
            chunks.append(chunk)
        return b"".join(chunks)

    def _raw_to_wav(self, raw):
        if raw.startswith(b"RIFF"):
            return raw
        if raw.startswith(b"\x02#!SILK_V3") or raw.startswith(b"#!SILK_V3"):
            return self._decode_silk(raw)
        raise VoiceRelayError("无法识别的语音格式，文件头: %r" % raw[:12])

    def _decode_silk(self, raw):
        cfg = self._cfg()
        root = os.path.normpath(str(cfg.get("silk_decoder_root") or ""))
        cli = os.path.join(root, "js", "cli.js")
        if not os.path.isfile(cli):
            raise VoiceRelayError("SILK 解码器不存在: %s" % cli)
        os.makedirs(TMP_DIR, exist_ok=True)
        work = tempfile.mkdtemp(prefix="silk_", dir=TMP_DIR)
        in_path = os.path.join(work, "in.silk")
        out_path = os.path.join(work, "out.wav")
        try:
            with open(in_path, "wb") as handle:
                handle.write(raw)
            node = str(cfg.get("node_cmd") or "node")
            proc = subprocess.run(
                [node, cli, "decode", in_path, out_path],
                cwd=root, capture_output=True, text=True, timeout=90)
            if proc.returncode != 0 or not os.path.isfile(out_path):
                raise VoiceRelayError(
                    "SILK 解码失败: %s" % ((proc.stderr or proc.stdout or "")[:200]))
            with open(out_path, "rb") as handle:
                wav = handle.read()
            if not wav.startswith(b"RIFF"):
                raise VoiceRelayError("SILK 解码输出不是 WAV")
            return wav
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _validate_wav(self, wav_bytes):
        cfg = self._cfg()
        max_mb = int(cfg.get("max_voice_mb") or 10)
        if len(wav_bytes) > max_mb * 1024 * 1024:
            raise VoiceRelayError("语音超过 %sMB" % max_mb)
        if not wav_bytes.startswith(b"RIFF"):
            raise VoiceRelayError("输入不是 WAV")
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as handle:
                rate = handle.getframerate()
                frames = handle.getnframes()
                duration = frames / float(rate or 1)
        except Exception as exc:
            raise VoiceRelayError("无法读取 WAV: %s" % exc)
        max_sec = int(cfg.get("max_voice_sec") or 60)
        if duration > max_sec:
            raise VoiceRelayError("语音时长 %.1fs 超过上限 %ss" % (duration, max_sec))
        if duration <= 0.1:
            raise VoiceRelayError("语音时长过短")

    # ------------------------------------------------------------------
    # 指令辅助
    # ------------------------------------------------------------------
    async def _cmd_pitch(self, owner, raw_message_list):
        session = self._session
        if session is None:
            raise VoiceRelayError("当前没有变声会话")
        if len(raw_message_list) <= 2:
            await self._send_dm(
                owner, "当前音高：%+d（范围 %s ~ %s）"
                % (session["pitch"], self._cfg().get("pitch_min"),
                   self._cfg().get("pitch_max")))
            return
        try:
            value = int(str(raw_message_list[2]).strip())
        except ValueError:
            raise VoiceRelayError("音高必须是整数半音，例如 变声.音高.10")
        low = int(self._cfg().get("pitch_min") or -12)
        high = int(self._cfg().get("pitch_max") or 12)
        if value < low or value > high:
            raise VoiceRelayError("音高范围 %s ~ %s" % (low, high))
        session["pitch"] = value
        await self._send_dm(owner, "音高已设为 %+d，下一条语音生效" % value)

    def _profiles_text(self):
        profiles = self._profiles()
        default = self._default_profile()
        lines = ["可用 RVC 音色："]
        for name, profile in profiles.items():
            mark = "（默认）" if name == default else ""
            lines.append("- %s%s：%s，默认音高 %+d"
                         % (name, mark, profile["model"],
                            int(profile.get("f0_up_key", 0))))
        return "\n".join(lines)

    def _params_text(self):
        session = self._session
        if session is not None:
            profile = session["profile"]
            name = session["profile_name"]
            pitch = session["pitch"]
        else:
            name = self._default_profile()
            profile = self._profile(name)
            pitch = int(profile.get("f0_up_key", 0))
        return ("音色：%s（%s）\n音高：%+d\n算法：%s\n索引率：%s\n保护率：%s\n"
                "响度混合：%s\n重采样：%s"
                % (name, profile["model"], pitch,
                   profile.get("f0_method", "rmvpe"),
                   profile.get("index_rate", 0.5),
                   profile.get("protect", 0.33),
                   profile.get("rms_mix_rate", 0.25),
                   profile.get("resample_sr", 0)))

    def _status_text(self):
        session = self._session
        if session is None:
            return "当前没有变声会话"
        elapsed = int(time.time() - session.get("started_at", time.time()))
        return ("变声会话：%s\n目标群：%s（%s）\n音色：%s\n音高：%+d\n"
                "已转发：%s 条\n队列：%s 条\n运行：%s 秒\n最后错误：%s"
                % (session.get("state"), session.get("alias"),
                   session.get("target"), session.get("profile_name"),
                   session.get("pitch", 0), session.get("forwarded", 0),
                   session["queue"].qsize(), elapsed,
                   session.get("last_error") or "无"))

    # ------------------------------------------------------------------
    # 消息
    # ------------------------------------------------------------------
    async def _send_dm(self, user_id, text):
        try:
            await self.b_s.sendmeassage_friend_async(
                int(user_id), self.b_s.message_chain_make(str(text)))
        except Exception as exc:
            self._log_exception("变声私聊发送失败", exc)

    async def _maybe_hint(self, user_id, text=None):
        cfg = self._cfg()
        if not cfg.get("hint_when_idle"):
            return
        now = time.time()
        cooldown = int(cfg.get("hint_cooldown_sec") or 600)
        if now - self._hint_at < cooldown:
            return
        self._hint_at = now
        await self._send_dm(
            user_id, text or "当前没有变声会话；发送 变声.帮助 查看用法。")

    def _log_exception(self, message, exc):
        if self.logger:
            try:
                self.logger.exception(message, exc)
            except Exception:
                pass