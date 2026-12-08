# -*- coding: utf-8 -*-
"""RVC HTTP API 客户端；只负责请求，不负责启停和显存调度。"""
import requests


class RvcClientError(RuntimeError):
    pass


class RvcClient:
    def __init__(self, api_base, infer_timeout=180, control_timeout=30):
        self.api_base = str(api_base or "http://127.0.0.1:8000").rstrip("/")
        self.infer_timeout = max(1, int(infer_timeout))
        self.control_timeout = max(1, int(control_timeout))

    def _url(self, path):
        return self.api_base + path

    @staticmethod
    def _error_from(resp):
        try:
            body = resp.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            message = body.get("error") or body.get("detail") or body.get("message")
            if message:
                return str(message)
        text = (resp.text or "").strip()
        return text[:300] or ("HTTP %s" % resp.status_code)

    def health(self):
        try:
            resp = requests.get(self._url("/health"), timeout=3)
        except Exception as exc:
            raise RvcClientError("RVC 未启动: %s" % exc)
        if resp.status_code != 200:
            raise RvcClientError("RVC 健康检查失败: %s" % self._error_from(resp))
        try:
            return resp.json()
        except Exception:
            return {"ok": True}

    def list_models(self):
        resp = requests.get(self._url("/models"), timeout=self.control_timeout)
        if resp.status_code != 200:
            raise RvcClientError("获取 RVC 模型失败: %s" % self._error_from(resp))
        try:
            body = resp.json()
        except Exception as exc:
            raise RvcClientError("RVC /models 响应不是 JSON: %s" % exc)
        models = body.get("models") if isinstance(body, dict) else body
        if not isinstance(models, list):
            raise RvcClientError("RVC /models 响应格式异常")
        return models

    def model_names(self):
        names = []
        for item in self.list_models():
            if isinstance(item, dict):
                name = item.get("model") or item.get("name")
            else:
                name = item
            if name:
                names.append(str(name))
        return names

    def load(self, model):
        resp = requests.post(
            self._url("/load"),
            data={"model": str(model)},
            timeout=self.control_timeout,
        )
        if resp.status_code != 200:
            raise RvcClientError("RVC 模型加载失败: %s" % self._error_from(resp))
        try:
            body = resp.json()
        except Exception as exc:
            raise RvcClientError("RVC /load 响应不是 JSON: %s" % exc)
        if not body.get("ok", False):
            raise RvcClientError("RVC 模型加载失败: %s" % (body.get("error") or body))
        return body

    def infer(self, wav_bytes, model, f0_up_key=0, f0_method="rmvpe",
              index_file="", index_rate=0.5, resample_sr=0,
              rms_mix_rate=0.25, protect=0.33, spk_id=0):
        if not wav_bytes:
            raise RvcClientError("RVC 输入音频为空")
        data = {
            "model": str(model),
            "f0_up_key": int(f0_up_key),
            "f0_method": str(f0_method or "rmvpe"),
            "index_file": str(index_file or ""),
            "index_rate": float(index_rate),
            "resample_sr": int(resample_sr),
            "rms_mix_rate": float(rms_mix_rate),
            "protect": float(protect),
            "spk_id": int(spk_id),
        }
        try:
            resp = requests.post(
                self._url("/infer"),
                files={"audio": ("voice.wav", wav_bytes, "audio/wav")},
                data=data,
                timeout=self.infer_timeout,
            )
        except Exception as exc:
            raise RvcClientError("RVC 推理请求失败: %s" % exc)
        if resp.status_code != 200:
            raise RvcClientError("RVC 推理失败: %s" % self._error_from(resp))
        if not resp.content or not resp.content.startswith(b"RIFF"):
            raise RvcClientError("RVC 推理返回的不是 WAV")
        return resp.content