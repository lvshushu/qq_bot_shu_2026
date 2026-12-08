import requests
import threading
import asyncio
import wave
import os
import hashlib
def _cache_path(text: str, voice_config: dict):
    """纯查询：算 md5 + 拼路径 + 查是否存在。无任何副作用（不碰网络/锁/GPU）。"""
    output_dir = voice_config["output_dir"]
    safe_name = hashlib.md5(text.encode("utf-8")).hexdigest()
    filepath = os.path.join(output_dir, f"{safe_name}.wav")
    return filepath, safe_name, os.path.exists(filepath)
def test_non_streaming():
    """使用非流式模式 - 最简单可靠"""

    response = requests.get(
        "http://127.0.0.1:9880/tts",
        params={
            "text": "测试流式输出",
            "text_lang": "zh",
            "ref_audio_path": "1.wav",
            "prompt_text": "白先生想采药，所以，七七来采。可是，白先生也来了",
            "prompt_lang": "zh",
            "streaming_mode": 0,  # 关键：关闭流式
            "media_type": "wav",
            "sample_steps": 32,
            "speed_factor": 1.0
        }
    )

    print(f"状态码: {response.status_code}")
    print(f"Content-Type: {response.headers.get('content-type')}")
    print(f"内容大小: {len(response.content)} bytes")

    if response.status_code == 200 and len(response.content) > 0:
        # 保存音频
        with open("output_non_stream.wav", "wb") as f:
            f.write(response.content)

        # 验证音频
        try:
            with wave.open("output_non_stream.wav", 'rb') as wav:
                duration = wav.getnframes() / wav.getframerate()
                print(f"✅ 成功！音频时长: {duration:.2f}秒")
                print(f"   采样率: {wav.getframerate()} Hz")
                print(f"   声道数: {wav.getnchannels()}")
        except Exception as e:
            print(f"⚠️ 文件可能损坏: {e}")

        return True
    else:
        if response.text:
            print(f"错误信息: {response.text}")
        return False
if __name__ == "__main__":
    test_non_streaming()

_voice_lock = threading.Lock()


def generate_voice_locked(text: str, voice_config: dict) -> bool:
    # ===== 缓存前置短路：命中则零副作用直接返回 =====
    filepath, safe_name, hit = _cache_path(text, voice_config)
    if hit:
        print(f"⏭️ 文件已存在，跳过生成: {safe_name}.wav")
        return True

    # ===== 以下才会碰 GPU / 权重 / 锁 =====
    try:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))))
        from services.gpu_arbiter import ensure_sovits
        ensure_sovits()
    except Exception:
        pass

    """串行执行：设置权重 + 生成语音，防止竞态"""
    with _voice_lock:
        weights_path = voice_config.get("weights_path")
        if weights_path:
            requests.get(
                "http://localhost:9880/set_sovits_weights",
                params={"weights_path": weights_path}
            )
        try:
            from services.gpu_arbiter import mark_busy, mark_idle, acquire_gpu, release_gpu
            mark_busy("voice")
        except Exception:
            mark_busy = mark_idle = acquire_gpu = release_gpu = None
        _held = False
        try:
            if acquire_gpu:
                acquire_gpu("voice")   # blocks until GPU free (serial with draw)
                _held = True
                try:
                    from services.gpu_arbiter import ensure_sovits
                    ensure_sovits()    # switch to SoVITS while holding lock
                except Exception:
                    pass
            return generate_voice(text, voice_config)
        finally:
            try:
                if _held and release_gpu:
                    release_gpu()
            except Exception:
                pass
            try:
                if mark_idle:
                    mark_idle("voice")
            except Exception:
                pass

def generate_voice(text: str, voice_config: dict) -> bool:
    """通用语音生成函数，参数从 JSON 配置读取"""
    output_dir = voice_config["output_dir"]
    safe_name = hashlib.md5(text.encode("utf-8")).hexdigest()
    filepath = os.path.join(output_dir, f"{safe_name}.wav")

    os.makedirs(output_dir, exist_ok=True)

    if os.path.exists(filepath):
        print(f"⏭️ 文件已存在，跳过生成: {safe_name}.wav")
        return True
    if output_dir=="data/output/ai_wav_dol_female":

        response = requests.get(
            "http://127.0.0.1:9880/tts",
            params={
                "text": text,
                "text_lang": "zh",
                "ref_audio_path": voice_config["ref_audio_path"],
                "prompt_text": voice_config["prompt_text"],
                "prompt_lang": "zh",
                "streaming_mode": 0,
                "media_type": "wav",
                "sample_steps": 32,
                "speed_factor": 1.5
            }
        )
    else:
        response = requests.get(
            "http://127.0.0.1:9880/tts",
            params={
                "text": text,
                "text_lang": "zh",
                "ref_audio_path": voice_config["ref_audio_path"],
                "prompt_text": voice_config["prompt_text"],
                "prompt_lang": "zh",
                "streaming_mode": 0,
                "media_type": "wav",
                "sample_steps": 32,
                "speed_factor": 1.0
            }
        )

    if response.status_code == 200 and len(response.content) > 0:
        with open(filepath, "wb") as f:
            f.write(response.content)
        print(f"✅ 生成成功: {safe_name}.wav")
        return True
    else:
        print(f"❌ 生成失败: {response.text}")
        return False


async def generate_voice_async(text: str, voice_config: dict) -> bool:
    """异步版语音生成，避免阻塞事件循环"""
    return await asyncio.to_thread(generate_voice_locked, text, voice_config)
