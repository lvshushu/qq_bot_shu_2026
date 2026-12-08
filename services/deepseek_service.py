# -*- coding: utf-8 -*-
"""DeepSeek prompt preprocessing. One API call returns {positive, negative, style}."""
import json
import requests


VALID_STYLES = ("anime", "realistic", "painting", "anime_pencil")

# 2026-10-13 重写：旧版提示词有 3000 多字符的硬规则（强制 anime、强制某些负词、
# 大量场景化的"必须/禁止"），会盖过用户原话。用户要求「不要受原有扩写提示词影响」，
# 因此改成以「忠实转译」为唯一目标的精简版：扩写只做翻译 + 通用质量词，不替用户改戏。
EXPANSION_VERSION = "v2-faithful-20261013"

STYLE_PROMPT = (
    "You translate a short user idea into Stable Diffusion tags. "
    "Return ONLY a JSON object with keys positive, negative, style.\n"
    "RULES (in priority order):\n"
    "1. FIDELITY FIRST. positive must express exactly what the user asked: subject, "
    "count, gender, species, action, clothing, setting, mood, and any style words. "
    "Do not add subjects, characters, props, or backstory the user did not mention.\n"
    "2. This is translation and normal tag expansion, NOT creative rewriting. "
    "Never sanitize, moralize, soften, or censor the user's idea. If the idea is "
    "adult or explicit, translate it faithfully and keep it OUT of negative.\n"
    "3. Append only generic quality tags (best quality, masterpiece, highly detailed).\n"
    "4. negative contains only technical defects: lowres, worst quality, low quality, "
    "jpeg artifacts, blurry, bad anatomy, bad hands, extra fingers, extra limbs, "
    "deformed, watermark, signature, text, username, logo, cropped. "
    "Never negate anything the user asked for.\n"
    "5. Never put the requested style or medium into negative (drawn art -> no "
    "anime/cartoon in negative; painting -> no oil/brushstroke in negative).\n"
    "6. positive and negative are English comma-separated SD tags. Drop Chinese that "
    "cannot be translated.\n"
    "7. style is exactly one of: anime, realistic, painting, anime_pencil. "
    "Follow the user's explicit wording. If the user is silent, use anime.\n"
    "8. Output raw JSON only, no markdown, no explanation."
)

FALLBACK_NEG = "lowres, bad anatomy, bad hands, worst quality, watermark, signature"


class DeepSeekService:
    API_URL = "https://api.deepseek.com/v1/chat/completions"

    def __init__(self, api_key="", model="deepseek-flash", timeout=30):
        self.api_key = api_key or ""
        self.model = model
        self.timeout = timeout

    def enhance(self, user_text):
        """One call. Returns dict {positive, negative, style}. Never raises."""
        return self.enhance_ex(user_text)["parsed"]

    def enhance_ex(self, user_text):
        """同 enhance，但额外把「API 完整返回」一并带出，供出图回执展示。

        返回 {"parsed": {positive, negative, style}, "raw": <模型原始回复文本>,
              "model": ..., "ok": bool, "elapsed": 秒, "error": str|None}
        永不抛异常。
        """
        text = (user_text or "").strip()
        out = {"positive": text, "negative": FALLBACK_NEG, "style": "anime"}
        meta = {"parsed": out, "raw": None, "model": self.model, "ok": False,
                "elapsed": 0.0, "error": None}
        if not self.api_key:
            meta["error"] = "未配置 deepseek_api_key，直接使用用户原文"
            return meta
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": STYLE_PROMPT},
                {"role": "user", "content": text},
            ],
            "temperature": 0.7,
            "stream": False,
        }
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Content-Type": "application/json",
        }
        import time as _time
        t0 = _time.time()
        try:
            r = requests.post(self.API_URL, headers=headers, json=payload, timeout=self.timeout)
            meta["elapsed"] = round(_time.time() - t0, 2)
            if r.status_code != 200:
                meta["error"] = "HTTP %s: %s" % (r.status_code, r.text[:200])
                return meta
            content = r.json()["choices"][0]["message"]["content"].strip()
            meta["raw"] = content
            if content.startswith("```"):
                content = content.strip("`")
                if content.lower().startswith("json"):
                    content = content[4:]
            data = json.loads(content)
            pos = str(data.get("positive") or text).strip()
            neg = str(data.get("negative") or FALLBACK_NEG).strip()
            st = str(data.get("style") or "anime").strip().lower()
            if st not in VALID_STYLES:
                st = "anime"
            meta["parsed"] = {"positive": pos, "negative": neg, "style": st}
            meta["ok"] = True
            return meta
        except Exception as e:
            meta["elapsed"] = round(_time.time() - t0, 2)
            meta["error"] = "%s: %s" % (type(e).__name__, e)
            return meta

    def judge(self, system_prompt, user_text, temperature=0.4):
        """通用 JSON 判定调用（供说说整合等功能复用）。

        返回值：解析成功的 dict；未配置 key、网络失败或返回非 JSON 时返回 {}。
        永不抛异常。
        """
        return self.judge_content(system_prompt, user_text, temperature)

    def judge_content(self, system_prompt, user_content, temperature=0.4,
                      reasoning_effort="none"):
        """通用 JSON 判定调用。user_content 可以是纯文本，也可以是 content parts 列表
        （带 image_url 时即为多模态请求）。

        reasoning_effort 默认 "none"：实测本 API 隐藏的 reasoning token 占掉 90% 以上
        输出消耗（一次 71 token 的回答里 65 个是 reasoning），关掉后 completion 降到 5。
        需要更强推理时传 "minimal"/"medium"。
        """
        if not self.api_key:
            return {}
        if isinstance(user_content, str) and not user_content.strip():
            return {}
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "stream": False,
        }
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Content-Type": "application/json",
        }
        try:
            r = requests.post(self.API_URL, headers=headers, json=payload, timeout=self.timeout)
            if r.status_code != 200:
                return {}
            content = r.json()["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.strip("`")
                if content.lower().startswith("json"):
                    content = content[4:]
            data = json.loads(content)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
