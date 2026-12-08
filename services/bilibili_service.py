from pathlib import Path

"""B绔欒棰戣В鏋愭湇鍔�"""

import re

import requests



VIEW_API = "https://api.bilibili.com/x/web-interface/view"

HEADERS = {

    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",

    "Referer": "https://www.bilibili.com/",

}



COOKIE_FILE = Path(__file__).resolve().parent.parent / "data" / "bilibili_cookie.txt"





def load_cookie() -> str:

    """浠� data/bilibili_cookie.txt 璇诲彇 B绔� Cookie"""

    if COOKIE_FILE.exists():

        return COOKIE_FILE.read_text(encoding="utf-8").strip()

    return ""





def extract_bvid(text: str) -> str:

    """浠庨摼鎺ユ垨绾� BVID 鎻愬彇 BVID"""

    if re.fullmatch(r"BV[0-9A-Za-z]{10}", text):

        return text

    m = re.search(r"(BV[0-9A-Za-z]{10})", text)

    if m:

        return m.group(1)

    raise ValueError(f"鏃犳硶鎻愬彇 BVID: {text}")





def get_video_info(bvid: str, cookie: str | None = None) -> dict:

    """鑾峰彇瑙嗛淇℃伅锛岃繑鍥� data 瀛楁"""

    params = {"bvid": bvid}

    headers = HEADERS.copy()

    if cookie is None:

        cookie = load_cookie()

    if cookie:

        headers["Cookie"] = cookie

    resp = requests.get(VIEW_API, params=params, headers=headers, timeout=10)

    resp.raise_for_status()

    data = resp.json()

    if data.get("code") != 0:

        raise RuntimeError(f"B绔欐帴鍙ｉ敊璇�: {data.get('message')}")

    return data["data"]


PLAYURL_API = "https://api.bilibili.com/x/player/playurl"

def get_video_streams(bvid: str, cid: int, cookie: str | None = None) -> dict:
    """获取视频/音频流地址，返回 {'video_url': ..., 'audio_url': ...}"""
    params = {"bvid": bvid, "cid": cid, "fnval": 16, "qn": 80}
    headers = HEADERS.copy()
    if cookie is None:
        cookie = load_cookie()
    if cookie:
        headers["Cookie"] = cookie
    resp = requests.get(PLAYURL_API, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"B站流接口错误: {data.get('message')}")
    dash = data["data"].get("dash")
    if not dash:
        return {}
    video_url = dash["video"][0]["baseUrl"] if dash.get("video") else ""
    audio_url = dash["audio"][0]["baseUrl"] if dash.get("audio") else ""
    return {"video_url": video_url, "audio_url": audio_url}



def download_audio_to_mp3(audio_url: str, title: str) -> str:
    """下载 B 站音频 m4a 并转成 mp3，返回 mp3 文件路径"""
    import subprocess
    from pathlib import Path
    out_dir = Path(__file__).resolve().parent.parent / "data" / "audio_cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", title)
    m4a_path = out_dir / f"{safe_title}.m4a"
    mp3_path = out_dir / f"{safe_title}.mp3"
    headers = HEADERS.copy()
    cookie = load_cookie()
    if cookie:
        headers["Cookie"] = cookie
    resp = requests.get(audio_url, headers=headers, stream=True, timeout=30)
    resp.raise_for_status()
    with open(m4a_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=1024 * 1024):
            f.write(chunk)
    ffmpeg = Path(__file__).resolve().parent.parent / "module" / "bilibilli" / "ffmpeg.exe"
    cmd = [str(ffmpeg), "-y", "-i", str(m4a_path), "-acodec", "libmp3lame", "-ab", "192k", str(mp3_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg 转码失败: {result.stderr}")
    return str(mp3_path)


def extract_page_index(text: str) -> int:
    """从 B 站链接中提取分集 p 参数，默认 1"""
    text = text.replace("&amp;", "&")
    m = re.search(r"[?&]p=(\d+)", text)
    if m:
        return int(m.group(1))
    return 1
