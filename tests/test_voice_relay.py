# -*- coding: utf-8 -*-
import asyncio
import base64
import copy
import io
import os
import unittest
import wave
from unittest import mock

from modules.group_message import GroupMessagePlugin
from modules.private import PrivateMessagePlugin
from services import voice_relay_service
from services.voice_relay_service import VoiceRelayService


class FakeLogger:
    def warning(self, *args, **kwargs):
        pass

    def exception(self, *args, **kwargs):
        pass


class FakeBase:
    def __init__(self):
        self.data = {
            "data/config.json": {
                "bot_qq": 1,
                "开放管理": True,
                "rvc": {
                    "default_profile": "南甜人",
                    "max_voice_sec": 60,
                    "max_voice_mb": 10,
                    "queue_max": 8,
                    "pitch_min": -12,
                    "pitch_max": 12,
                    "hint_when_idle": True,
                    "hint_cooldown_sec": 600,
                    "stop_wait_sec": 2,
                },
            },
            "data/rvc_config.json": {
                "南甜人": {
                    "model": "jwb1.pth",
                    "f0_up_key": 12,
                    "f0_method": "rmvpe",
                    "index_rate": 0.6,
                    "protect": 0.45,
                    "rms_mix_rate": 0.25,
                },
                "鱼": {
                    "model": "dol_female_e60_s6660.pth",
                    "f0_up_key": 12,
                },
            },
            "data/group/config.json": {
                "功能": {"变声转发": [123]},
            },
            "data/group/group_alias.json": {"主群": 123},
        }
        self.dms = []
        self.group_messages = []
        self.records = []
        self.groups = [{"group_id": 123}]
        self.voice_wav = make_wav(0.5)

    def read_data(self, path):
        return copy.deepcopy(self.data.get(path, {}))

    def save_data(self, value, path):
        self.data[path] = copy.deepcopy(value)

    def message_chain_make(self, text):
        return [{"type": "text", "data": {"text": text}}]

    def message_chain_make_wav(self, file):
        return [{"type": "record", "data": {"file": file}}]

    async def sendmeassage_friend_async(self, user_id, chain):
        self.dms.append((user_id, chain[0]["data"]["text"]))

    async def sendmessage_group_async(self, group_id, chain):
        self.group_messages.append((group_id, chain))

    def get_group_list(self):
        return self.groups

    def get_record(self, file=None, file_id=None, out_format=None, timeout=60):
        if out_format == "wav":
            return {"base64": base64.b64encode(self.voice_wav).decode()}
        raise RuntimeError("not found")

    def send_group_record(self, group_id, file_url):
        self.records.append((group_id, file_url))
        return {"retcode": 0}


class FakeClient:
    def __init__(self, out_wav):
        self.out_wav = out_wav
        self.loaded = []
        self.inferred = []

    def health(self):
        return {"ok": True}

    def model_names(self):
        return ["jwb1.pth", "dol_female_e60_s6660.pth"]

    def load(self, model):
        self.loaded.append(model)
        return {"ok": True}

    def infer(self, wav_bytes, **kwargs):
        self.inferred.append((wav_bytes, kwargs))
        return self.out_wav


def make_wav(seconds, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


class VoiceRelayServiceTest(unittest.TestCase):
    def setUp(self):
        self.base = FakeBase()
        self.service = VoiceRelayService(self.base, FakeLogger())
        self.out_wav = make_wav(0.4)

    def test_start_requires_group_enable(self):
        self.base.data["data/group/config.json"] = {"功能": {"变声转发": []}}
        raw = "变声.开始@主群"
        asyncio.run(self.service.handle_command(
            {}, 1, 1, raw, raw.split(".")))
        self.assertIsNone(self.service._session)
        self.assertTrue(any("未启用变声转发" in text for _, text in self.base.dms))

    def test_start_success_and_pitch(self):
        self.service._rvc_weights_path = lambda model: __file__
        self.service._group_has_bot = lambda gid: True
        self.service._client = lambda: FakeClient(self.out_wav)
        with mock.patch.object(voice_relay_service.gpu_arbiter,
                               "ensure_rvc", return_value=True), \
                mock.patch.object(voice_relay_service.gpu_arbiter,
                                  "begin_voice_session"), \
                mock.patch.object(voice_relay_service.gpu_arbiter,
                                  "end_voice_session"):
            async def run():
                raw = "变声.开始@主群"
                await self.service.handle_command({}, 1, 1, raw, raw.split("."))
                session = self.service._session
                await session["start_task"]
                self.assertEqual(session["state"], "ready")
                raw = "变声.音高.10"
                await self.service.handle_command({}, 1, 1, raw, raw.split("."))
                self.assertEqual(session["pitch"], 10)
                await self.service._cmd_stop(1)
            asyncio.run(run())

    def test_record_enqueue_and_non_owner_ignored(self):
        session = {
            "state": "ready",
            "queue": asyncio.Queue(maxsize=2),
            "owner": 1,
        }
        self.service._session = session
        data = {"message_id": 7, "message": [
            {"type": "record", "data": {"file": "a.amr"}}]}
        ok = asyncio.run(self.service.handle_record(data, 1, 1))
        self.assertTrue(ok)
        self.assertEqual(session["queue"].qsize(), 1)
        ok = asyncio.run(self.service.handle_record(data, 2, 1))
        self.assertFalse(ok)

    def test_process_item_sends_group_record_and_cleans_temp(self):
        session = {
            "owner": 1,
            "target": 123,
            "state": "ready",
            "pitch": 12,
            "profile_name": "南甜人",
            "profile": {"model": "jwb1.pth", "f0_method": "rmvpe"},
            "forwarded": 0,
        }
        client = FakeClient(self.out_wav)
        self.service._client = lambda: client
        self.service._session = session
        with mock.patch.object(voice_relay_service.gpu_arbiter,
                               "mark_busy"), \
                mock.patch.object(voice_relay_service.gpu_arbiter,
                                  "mark_idle"), \
                mock.patch.object(voice_relay_service.gpu_arbiter,
                                  "acquire_gpu", return_value=True), \
                mock.patch.object(voice_relay_service.gpu_arbiter,
                                  "release_gpu"):
            asyncio.run(self.service._process_item(
                session, {"file": "a.amr", "message_id": 8}))
        self.assertEqual(session["forwarded"], 1)
        self.assertEqual(len(self.base.records), 1)
        group_id, file_url = self.base.records[0]
        self.assertEqual(group_id, 123)
        self.assertTrue(file_url.startswith("file://"))
        local = file_url[len("file://"):].replace("/", os.sep)
        self.assertFalse(os.path.exists(local))
        self.assertEqual(client.inferred[0][1]["f0_up_key"], 12)

    def test_silk_header_detection_and_decoder_fallback(self):
        called = []

        def fake_decode(raw):
            called.append(raw)
            return self.out_wav

        self.service._decode_silk = fake_decode
        wav = self.service._raw_to_wav(b"\x02#!SILK_V3" + b"abc")
        self.assertEqual(wav, self.out_wav)
        self.assertTrue(called)

    def test_validate_wav_duration(self):
        self.service._validate_wav(make_wav(1.0))
        with self.assertRaises(voice_relay_service.VoiceRelayError):
            self.service._validate_wav(make_wav(61.0))

    def test_target_enabled_and_alias(self):
        self.assertTrue(self.service._target_enabled(123))
        target, alias = self.service._resolve_target("主群")
        self.assertEqual((target, alias), (123, "主群"))


class GroupSensitiveFeatureTest(unittest.TestCase):
    def setUp(self):
        self.base = FakeBase()
        self.plugin = GroupMessagePlugin(logger=FakeLogger(), base_service=self.base)

    def test_private_registry_has_voice_relay_before_voice(self):
        plugin = PrivateMessagePlugin(logger=FakeLogger(), base_service=self.base)
        names = [r.name for r in plugin._registry.routes("private")]
        self.assertLess(names.index("voice_relay"), names.index("voice"))

    def test_private_cannot_enable_voice_relay(self):
        plugin = PrivateMessagePlugin(logger=FakeLogger(), base_service=self.base)
        config = {"功能": {}}
        ok = asyncio.run(plugin._handle_func_switch(
            {}, 1, 1, ["启用功能", "变声转发", "123"]))
        self.assertTrue(ok)
        self.assertNotIn("变声转发", config["功能"])
        self.assertTrue(any("只能在目标群启用" in text
                            for _, text in self.base.dms))

    def test_only_bot_qq_can_enable_voice_relay(self):
        config = {"功能": {}}
        ok = asyncio.run(self.plugin._handle_func_switch(
            {}, config, 123, 2, "启用功能.变声转发",
            ["启用功能", "变声转发"]))
        self.assertFalse(ok)
        self.assertNotIn("变声转发", config["功能"])

        ok = asyncio.run(self.plugin._handle_func_switch(
            {}, config, 123, 1, "启用功能.变声转发",
            ["启用功能", "变声转发"]))
        self.assertTrue(ok)
        self.assertIn(123, config["功能"]["变声转发"])

    def test_enable_all_skips_voice_relay(self):
        config = {"功能": {"变声转发": [], "天气": []}}
        ok = asyncio.run(self.plugin._handle_enable_all(
            {}, config, 123, "启用全部功能", ["启用全部功能"]))
        self.assertTrue(ok)
        self.assertNotIn(123, config["功能"]["变声转发"])
        self.assertIn(123, config["功能"]["天气"])


if __name__ == "__main__":
    unittest.main()