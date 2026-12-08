import requests
import json


class NeteaseCloudService:
    """
    网易云音乐 API 服务
    对接本地 NeteaseCloudMusicApi（端口 4000）
    支持传入完整 cookie 获取完整版歌曲
    """

    def __init__(self, base_url: str = "http://localhost:4000", cookie: str = ""):
        self.base_url = base_url.rstrip("/")
        self.cookie = cookie

    def _get(self, endpoint: str, params: dict = None):
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = {"Cookie": self.cookie} if self.cookie else {}
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=15)
            return resp.json()
        except Exception as e:
            return {"code": -1, "msg": f"请求失败: {e}"}

    def _post(self, endpoint: str, data: dict = None):
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = {"Cookie": self.cookie} if self.cookie else {}
        try:
            resp = requests.post(url, data=data, headers=headers, timeout=15)
            return resp.json()
        except Exception as e:
            return {"code": -1, "msg": f"请求失败: {e}"}

    def send_captcha(self, phone: str, ctcode: str = "86"):
        return self._get("captcha/sent/v1", {"phone": phone, "ctcode": ctcode})

    def login_cellphone_captcha(self, phone: str, captcha: str, ctcode: str = "86"):
        return self._get("login/cellphone", {"phone": phone, "captcha": captcha, "ctcode": ctcode})

    def login_cellphone_password(self, phone: str, password: str, ctcode: str = "86"):
        return self._get("login/cellphone", {"phone": phone, "password": password, "ctcode": ctcode})

    def login_status(self):
        return self._get("login/status")

    def search(self, keywords: str, limit: int = 5, search_type: int = 1):
        return self._get("search", {"keywords": keywords, "limit": limit, "type": search_type})

    def song_url(self, song_id: str):
        return self._get("song/url", {"id": song_id})

    def song_url_v1_302(self, song_id: str, level: str = "lossless"):
        return self._get("song/url/v1/302", {"id": song_id, "level": level})

    def song_detail(self, song_ids: str):
        return self._get("song/detail", {"ids": song_ids})


if __name__ == "__main__":
    service = NeteaseCloudService()
    print("NeteaseCloudService 模块加载成功")
