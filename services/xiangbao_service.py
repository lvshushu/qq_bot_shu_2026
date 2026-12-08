"""香包（ykcjr）多账号服务 —— 由 wuguan/注册购买流程/main.py 正式化迁移而来。

相对原脚本的改动：
  1. 去掉未使用的 matplotlib.font_manager.json_load 导入（无用且拖慢启动）；
  2. 数据文件路径改为「先按原样、再按项目根」解析，不再依赖进程工作目录；
  3. daily_random_award()：以「今日已签 3 个号」为目标，失败账号标记后继续尝试，
     命中每 IP 3 次限制立即停止；签到明细日志保留 14 天，并返回 bot 自报文本。

凭据与账号数据仍存放在 data/香包/data.json（已被 .gitignore 隔离，不入版本库）。
"""
import base64
import json
import os
import random
import threading
import time
from datetime import datetime, timedelta

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_FILE = os.path.join(PROJECT_ROOT, "data", "香包", "data.json")

# 业务 API 域名：p2.ykcjr.cn（失效）→ p2.hgfucly.cn（2026-10 过期）→ p.fjgxfw.cn（2026-11-12 实测可用）。
# 如需自定义，可在 data/config.json 增加 {"xiangbao": {"api_base": "https://..."}}。
DEFAULT_API_BASE = "https://p.fjgxfw.cn"
API_BASE = DEFAULT_API_BASE

_DATA_LOCK = threading.RLock()

AWARD_LOG_DIR = os.path.join(PROJECT_ROOT, "data", "香包", "award_logs")
RAW_LOG_DIR = os.path.join(AWARD_LOG_DIR, "raw")
AWARD_LOG_KEEP_DAYS = 14
AWARD_IP_LIMIT_CODES = {
    "reward.ip.daily.limit",
    "reward.ip.window.limit",
    "reward.deny_ip_daily_member_limit",
    "reward.deny_ip_daily_limit",
}
AWARD_ALREADY_CODES = {"singInAward.has.received", "already.signed.in.today"}

def _url(path):
    """拼业务接口完整 URL。"""
    return API_BASE.rstrip("/") + path


def load_api_base():
    """可选：从 data/config.json 的 xiangbao.api_base 覆盖域名。失败保持默认。"""
    global API_BASE
    try:
        cfg = read_data("data/config.json") or {}
        override = str(((cfg.get("xiangbao") or {}).get("api_base") or "")).strip()
        if override:
            API_BASE = override.rstrip("/")
    except Exception:
        pass
    return API_BASE



def resolve_path(path):
    """解析数据文件路径：先按原样试，再按项目根试，最后兜底到香包数据文件。"""
    if os.path.isabs(path) and os.path.exists(path):
        return path
    if os.path.exists(path):
        return path
    candidate = os.path.join(PROJECT_ROOT, str(path).replace("/", os.sep))
    if os.path.exists(candidate):
        return candidate
    stripped = str(path).lstrip("./").lstrip(".\\")
    fallback = os.path.join(PROJECT_ROOT, stripped.replace("/", os.sep))
    if os.path.exists(fallback):
        return fallback
    if "香包" in str(path) and str(path).endswith(".json"):
        return DEFAULT_DATA_FILE
    return path


def save_data(information_json, file):  # 这个函数用来存储信息
    with _DATA_LOCK:
        path = resolve_path(file)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(information_json, f, ensure_ascii=False, indent=4)
        os.replace(tmp, path)


def read_data(file):  # 这个函数用来读取信息
    with _DATA_LOCK:
        with open(resolve_path(file), "r", encoding="utf-8") as f:
            return json.load(f)

def write_new_account(json_data):
    token=json_data["token"]
    username=json_data["username"]
    password=json_data["password"]

    try:
        data_all=read_data("../../data/香包/data.json")
    except Exception as e:
        data_all = read_data("data/香包/data.json")
    data_all["accounts"][username]={
        "password": password,"token": token
    }
    try:
        save_data(data_all, "../../data/香包/data.json")
    except Exception as e:
        save_data(data_all, "data/香包/data.json")

def encode_data(obj):
    """对应 JS 的 En() 函数"""
    # 1. JSON 序列化后 Base64 编码（对应 fs 函数，处理 Unicode）
    json_str = json.dumps(obj, ensure_ascii=False)
    t = base64.b64encode(json_str.encode("utf-8")).decode("ascii")

    # 2. 统计等号数量
    n = t.count("=")

    # 3. 取首字符
    r = t[0]

    # 4. 去掉首字符
    o = t[1:]

    # 5. 计算插入位置
    s = len(t) - 1 - n

    # 6. 字符移位 + 移除等号
    result = o[:s] + r + o[s:]

    return result


def decode_data(s):
    """对应 JS 的 ps() + Vs() 函数"""
    # 1. 还原等号（对应 ps 函数）
    # 找到最后一个非 "=" 字符的位置，将等号补到末尾
    m = 0
    for r in range(len(s) - 1, 0, -1):
        if s[r] != "=":
            # 字符移位还原 + 补等号
            s = s[r] + s[0:r] + "=" * m
            break
        else:
            m += 1

    # 2. Base64 解码（对应 Ts 函数）
    decoded_bytes = base64.b64decode(s)
    return decoded_bytes.decode("utf-8")


import requests


def create_guest():#游客
    """
    调用创建访客接口，打印返回值
    """
    url = _url(f"/api/front/member/v2/createGuest")
    headers = {
        "accept": "application/json, text/plain, */*",
        "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
        "ciphertextversion": "1.0",
        "content-type": "application/json",
        "entryfrom": "WAP",
        "origin": API_BASE,
        "priority": "u=1, i",
        "sec-ch-ua": '"Not=A?Brand";v="99", "Microsoft Edge";v="151", "Chromium";v="151"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin"}

    try:
        response = requests.post(url, headers=headers)
        print(f"状态码: {response.status_code}")
        print(f"响应头: {dict(response.headers)}")
        a=response.json()
        decoded_bytes = decode_data(a["data"])
        json_data = json.loads(decoded_bytes)
        write_new_account(json_data)
        print(json_data)
        return json_data
    except requests.exceptions.RequestException as e:
        print(f"请求失败: {e}")
        return None



    """{"username":"0145468006","password":"xtutjc","token":"eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJtaCIsImlkIjoiMmM5MzgwODI5ZmY4YTI3OTAxOWZmOGIzYWVhNzIyYmMiLCJleHAiOjE4MTgxMTk5NTN9.aBAgKBQkQOMt6qPWOpATePItqJoXgAUqvEDQiytgKXU"}"""
class PlayerXiangBao:
    def __init__(self, username):
        self.username = username
        try:
            self.password = read_data("../../data/香包/data.json")["accounts"][username]["password"]
            self.token = "Bearer " + read_data("../../data/香包/data.json")["accounts"][username]["token"]
        except Exception as e:
            self.password = read_data("data/香包/data.json")["accounts"][username]["password"]
            self.token = "Bearer " + read_data("data/香包/data.json")["accounts"][username]["token"]

        self.balance = 0
        self.userType = None
        self.signed_today = False  # 今日签到状态（以 /signIn/list 为准）
        self.signed_date = ""      # 本地签到日期，避免历史 signed_today 永久排除账号
        self.sign_list = []
        self.risk_controlled = False
        self.risk_frozen_balance = 0
        self.profile_ok = False
        self.sign_status_ok = False
        self.last_sign_list_raw = {}
        self.balance_before = None
        self.balance_after = None
        self.last_error = ""
        self.last_error_code = ""

        # 防止 login() 失败导致 get_profile 死循环
        self._login_retried = False

        # 获取profile信息
        self.get_profile()
        self.get_sign_list()
        if self.userType == "GUEST":
            if self.update_phone():
                self.get_profile()
                self.get_sign_list()
        self.update_info()
    def update_personnal_info(self):
        pass
    def _headers(self, auth=True):
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "ciphertextversion": "1.0",
            "content-type": "application/json",
            "entryfrom": "WAP",
            "origin": API_BASE,
            "priority": "u=1, i",
            "sec-ch-ua": '"Not=A?Brand";v="99", "Microsoft Edge";v="151", "Chromium";v="151"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin"}
        if auth:
            headers["authorization"] = self.token
        return headers

    def update_phone(self):
        """游客绑定随机手机号；最多尝试 5 次，避免接口异常时死循环。"""
        url = _url("/api/front/member/updateCellphoneNumber")
        for _ in range(5):
            try:
                phone_number = random.randint(10000000000, 19999999999)
                encoded = encode_data({"cellphoneNumber": str(phone_number)})
                response = requests.put(
                    url, headers=self._headers(),
                    json={"data": encoded}, timeout=20)
                body = response.json()
                raw = body.get("data") or ""
                decoded = decode_data(raw) if raw else ""
                if not decoded or "errorCode" in decoded:
                    continue
                print(f"[{self.username}] 手机号绑定成功: {phone_number}")
                return True
            except Exception as exc:
                self.last_error = "update_phone.failed: {}".format(exc)
        print(f"[{self.username}] 手机号绑定失败（已尝试 5 次）")
        return False

    def get_sign_list(self):
        """读取 7 天签到面板；today.received 只是服务端“已领标记”，不等于余额到账。"""
        try:
            response = requests.get(
                _url("/api/front/member/signIn/list"),
                headers=self._headers(), timeout=20)
            raw_text = response.text
            body = response.json()
            data = body.get("data")
            if isinstance(data, str):
                data = json.loads(decode_data(data))
            self.last_sign_list_raw = {
                "status_code": response.status_code,
                "response_text": raw_text,
                "decoded": data,
            }
            if not isinstance(data, list):
                self.last_error = "sign_list.invalid: {}".format(str(body)[:200])
                return []
            self.sign_list = data
            self.sign_status_ok = True
            for item in data:
                if item.get("today"):
                    self.signed_today = bool(item.get("received"))
                    break
            return data
        except Exception as exc:
            self.last_sign_list_raw = {
                "error": "{}: {}".format(type(exc).__name__, exc)}
            self.last_error = "sign_list.failed: {}".format(exc)
            return []

    def get_profile(self):
        """
        获取用户资料
        Returns:
            dict: 解码后的用户资料数据
        """
        url = _url("/api/front/member/profile")

        try:
            response = requests.get(url, headers=self._headers(), timeout=20)
            response_json = response.json()

            if "data" in response_json:
                decoded_data = decode_data(response_json["data"])
                data_json = json.loads(decoded_data)

                self.balance = data_json["balance"]
                self.userType = data_json["userType"]
                self.profile_ok = True
                self.risk_controlled = bool(data_json.get("registerRiskControlled"))
                self.risk_frozen_balance = float(data_json.get("riskFrozenBalance") or 0)

                # 旧版接口的 signedToday 只作兜底；新版以 /signIn/list 的 today.received 为准
                if data_json.get("signedToday"):
                    self.signed_today = True

                self.update_info()
                print(f"[资料] {self.username} | 余额:{self.balance} | 类型:{self.userType} "
                      f"| 已签到:{self.signed_today} | 风控:{self.risk_controlled}")
                return data_json

            elif "message" in response_json:
                if not self._login_retried:
                    print(f"[{self.username}] 未登录,尝试重新登录")
                    self._login_retried = True
                    self.login()
                    return self.get_profile()
                else:
                    self.last_error = "profile.unauthorized: {}".format(
                        response_json.get("message"))
                    print(f"[{self.username}] 登录重试仍失败,跳过此账号")
                    return None

            else:
                self.last_error = "profile.no_data: {}".format(str(response_json)[:200])
                print(f"[资料] {self.username} 响应无 data 字段")
                return response_json

        except requests.exceptions.RequestException as e:
            self.last_error = "profile.network: {}".format(e)
            print(f"[{self.username}] 请求失败: {e}")
            return None
        except json.JSONDecodeError as e:
            self.last_error = "profile.decode: {}".format(e)
            print(f"[{self.username}] JSON 解析失败: {e}")
            return None
        except KeyError as e:
            self.last_error = "profile.key: {}".format(e)
            print(f"[{self.username}] 响应缺少字段: {e}")
            return None

    def update_info(self):
        with _DATA_LOCK:
            try:
                data_all = read_data("../../data/香包/data.json")
            except Exception:
                data_all = read_data("data/香包/data.json")

            acc = data_all["accounts"][self.username]
            acc["token"] = self.token.replace("Bearer ", "")
            if self.profile_ok:
                acc["balance"] = self.balance
                acc["userType"] = self.userType
                acc["risk_controlled"] = self.risk_controlled
                acc["risk_frozen_balance"] = self.risk_frozen_balance
            if self.sign_status_ok or self.signed_today:
                acc["signed_today"] = self.signed_today
                acc["signed_date"] = time.strftime("%Y-%m-%d") if self.signed_today else ""

            try:
                save_data(data_all, "../../data/香包/data.json")
            except Exception:
                save_data(data_all, "data/香包/data.json")
            _sync_data0()

    def award(self):
        """签到；完整保留签到接口返回，返回结构化结果供上层判定。"""
        self.balance_before = self.balance
        raw = {
            "date": time.strftime("%Y-%m-%d"),
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "account": self.username,
            "endpoint": "/api/front/member/signIn/award",
            "balance_before": self.balance_before,
            "signed_today_before": self.signed_today,
            "userType": self.userType,
            "risk_controlled": self.risk_controlled,
            "risk_frozen_balance": self.risk_frozen_balance,
        }
        try:
            return self._award_impl(raw)
        finally:
            self.balance_after = self.balance
            raw["balance_after"] = self.balance_after
            raw["balance_delta"] = (
                float(self.balance_after) - float(self.balance_before)
                if self.balance_after is not None and self.balance_before is not None
                else None)
            raw["signed_today_after"] = self.signed_today
            raw["last_error_code"] = self.last_error_code
            raw["last_error"] = self.last_error
            sign_raw = self.last_sign_list_raw or {}
            raw["sign_list_status"] = sign_raw.get("status_code")
            raw["sign_list_response"] = sign_raw.get("response_text")
            raw["sign_list_decoded"] = sign_raw.get("decoded")
            _append_raw_award_log(raw)

    def _award_impl(self, raw):
        self.last_error = ""
        self.last_error_code = ""
        if self.signed_today:
            print(f"[{self.username}] 签到面板显示今日已领（received=true），跳过")
            return {"errorCode": "already.signed.in.today", "message": "今天已签到"}

        today = time.strftime("%Y-%m-%d")

        if self.userType == "GUEST":
            self.last_error_code = "guest.not.allowed"
            self.last_error = "游客账号不允许签到"
            print(f"[{self.username}] 游客账号不允许签到")
            return {"errorCode": "guest.not.allowed", "message": self.last_error}

        try:
            response = requests.get(
                _url("/api/front/member/signIn/award"),
                headers=self._headers(), timeout=20)
            raw["status_code"] = response.status_code
            raw["response_text"] = response.text
            response_json = response.json()

            if "data" not in response_json:
                raw["response_json"] = response_json
                if response.status_code == 200:
                    # 200 空响应：刷新资料确认余额是否到账，由上层判定是否真成功
                    self.get_profile()
                    self.get_sign_list()
                    self.update_info()
                    delta = (self.balance - self.balance_before
                             if self.balance_before is not None else None)
                    raw["balance_delta"] = delta
                    if delta is not None and delta <= 0:
                        msg = "服务端 200 空响应但余额未增加（{} -> {}）".format(
                            self.balance_before, self.balance)
                        self.last_error_code = "reward.not.credited"
                        self.last_error = msg
                        print(f"[{self.username}] {msg}")
                        return {"errorCode": "reward.not.credited", "message": msg}
                    print(f"[{self.username}] 签到成功（空响应，余额已增加）")
                    return {"success": True}
                message = str(response_json.get("message") or response.text[:200])
                self.last_error_code = "response.no_data"
                self.last_error = message
                print(f"[{self.username}] 响应无 data: {message}")
                return {"errorCode": "response.no_data", "message": message}

            decoded_data = decode_data(response_json["data"])
            data_json = json.loads(decoded_data)
            raw["decoded"] = data_json

            if data_json.get("errorCode"):
                ec = str(data_json["errorCode"]).replace("\\_", "_")
                message = str(data_json.get("message") or "")
                self.last_error_code = ec
                self.last_error = message
                if ec == "singInAward.has.received":
                    print(f"[{self.username}] 服务器返回已签到（has.received）")
                    self.signed_today = True
                    self.get_sign_list()
                    self.update_info()
                else:
                    print(f"[{self.username}] 签到失败: {ec} {message}")
                return data_json

            delivery_state = str(data_json.get("deliveryState") or "")
            risk_frozen = bool(data_json.get("riskFrozen"))
            if risk_frozen or delivery_state.upper() == "FROZEN":
                msg = ("签到奖励被风控冻结（deliveryState={}, riskFrozen={}, amount={}）"
                       .format(delivery_state or "-", risk_frozen, data_json.get("amount")))
                self.last_error_code = "reward.frozen"
                self.last_error = msg
                self.signed_today = False
                self.get_profile()
                self.get_sign_list()
                self.signed_today = False
                self.sign_status_ok = False
                self.update_info()
                print(f"[{self.username}] {msg}")
                return {"errorCode": "reward.frozen", "message": msg}

            print(f"[{self.username}] 签到接口返回成功，刷新余额确认")
            self.get_profile()
            self.get_sign_list()
            delta = (self.balance - self.balance_before
                     if self.balance_before is not None else None)
            raw["balance_delta"] = delta
            if delta is not None and delta <= 0:
                # 服务端说成功但余额没涨：不写 signed_today / sign_in_records，留待复核
                msg = "服务端返回成功但余额未增加（{} -> {}）".format(
                    self.balance_before, self.balance)
                self.last_error_code = "reward.not.credited"
                self.last_error = msg
                self.signed_today = False
                self.sign_status_ok = False
                self.update_info()
                print(f"[{self.username}] {msg}")
                return {"errorCode": "reward.not.credited", "message": msg}

            self.signed_today = True
            self.signed_date = today
            with _DATA_LOCK:
                try:
                    fresh = read_data("../../data/香包/data.json")
                except Exception:
                    fresh = read_data("data/香包/data.json")
                fresh.setdefault("sign_in_records", {})[self.username] = today
                try:
                    save_data(fresh, "../../data/香包/data.json")
                except Exception:
                    save_data(fresh, "data/香包/data.json")
            self.update_info()
            return data_json

        except requests.exceptions.RequestException as e:
            raw["error"] = "{}: {}".format(type(e).__name__, e)
            self.last_error_code = "network.error"
            self.last_error = str(e)
            print(f"[{self.username}] 请求失败: {e}")
            return {"errorCode": "network.error", "message": str(e)}
        except json.JSONDecodeError as e:
            raw["decode_error"] = "{}: {}".format(type(e).__name__, e)
            self.last_error_code = "response.decode.failed"
            self.last_error = str(e)
            print(f"[{self.username}] JSON 解析失败: {e}")
            return {"errorCode": "response.decode.failed", "message": str(e)}
    def get_video_Info(self,video_id="2c9380839ff9ea44019ffa39fd426cff"):
        url = _url(f"/api/front/video/{video_id}")
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "authorization": self.token,
            "ciphertextversion": "1.0",
            "content-type": "application/json",
            "entryfrom": "WAP",
            "origin": API_BASE,
            "priority": "u=1, i",
            "sec-ch-ua": '"Not=A?Brand";v="99", "Microsoft Edge";v="151", "Chromium";v="151"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin"}
        try:
            # 使用 GET 请求
            response = requests.get(url, headers=headers)
            print(f"状态码: {response.status_code}")
            print(f"响应内容: {response.text}")

            # 解析响应
            response_json = response.json()

            # 检查是否有 data 字段
            if "data" in response_json:
                # 解码 data 字段
                decoded_data = decode_data(response_json["data"])
                # 将解码后的 JSON 字符串转换为字典
                data_json=json.loads(decoded_data)
                print(data_json)
                return data_json
            else:
                print("响应中没有 data 字段")
                return response_json

        except requests.exceptions.RequestException as e:
            print(f"请求失败: {e}")
            return None
        except json.JSONDecodeError as e:
            print(f"JSON 解析失败: {e}")
            return None
    def open_video(self,videoId="00"):
        url = _url(f"/api/front/video/openVideo/{videoId}")
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "authorization": self.token,
            "ciphertextversion": "1.0",
            "content-type": "application/json",
            "entryfrom": "WAP",
            "origin": API_BASE,
            "priority": "u=1, i",
            "sec-ch-ua": '"Not=A?Brand";v="99", "Microsoft Edge";v="151", "Chromium";v="151"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin"}
        try:
            # 使用 GET 请求
            response = requests.get(url, headers=headers)
            print(f"状态码: {response.status_code}")
            print(f"响应内容: {response.text}")

            # 解析响应
            response_json = response.json()

            # 检查是否有 data 字段
            if "data" in response_json:
                # 解码 data 字段
                decoded_data = decode_data(response_json["data"])
                # 将解码后的 JSON 字符串转换为字典
                data_json = json.loads(decoded_data)
                print(data_json)
                if data_json["playUrl"]:
                    self.updata_video_url(videoId=videoId,url=data_json["playUrl"])
                """{"playUrl":"/api/front/video/v2/m3u8?data=uAbx35B0Kr61JVQGJz6fPEYeXBToek%2ByhPWzmq2z0uZbxBI5zmL4jsSxqUKwCewQ%2B3Y%2FNDrL0zhEphcnGRw7RpbyVhv6sXQFeFp%2FTPNM3C1%2FrU3hJls%2B7K6RFhZezyMalk1He7Bn54DuaJJj122ZGaBJUYL%2BnEarcvtYnUkloO3zlRqXNd5bvrgZsL1VwVD5ZHUBTZTMEIIGApypQh9XDw%3D%3D","expiresAt":1786638583258}"""
                print(data_json)
                return data_json
            else:
                print("响应中没有 data 字段")
                return response_json

        except requests.exceptions.RequestException as e:
            print(f"请求失败: {e}")
            return None
        except json.JSONDecodeError as e:
            print(f"JSON 解析失败: {e}")
            return None
    def updata_video_url(self,videoId="00",url="url"):
        try:
            data_all=read_data("../../data/香包/data.json")
            data_all["lock_less"][videoId]=[self.username,url]
            save_data(data_all, "../../data/香包/data.json")
        except Exception as e:
            data_all=read_data("data/香包/data.json")
            data_all["lock_less"][videoId]=[self.username,url]
            save_data(data_all, "data/香包/data.json")
    def login(self):
        url = _url(f"/api/login")

        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "channelid": "0",
            "content-type": "application/json",
            "entryfrom": "WAP",
            "origin": API_BASE,
            "priority": "u=1, i",
            "sec-ch-ua": '"Not=A?Brand";v="99", "Microsoft Edge";v="151", "Chromium";v="151"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36 Edg/151.0.0.0"
        }

        # 请求体
        payload = {
            "lang": "zh_CN",
            "username": self.username,
            "password": self.password
        }

        try:
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            response_json = response.json()
            if "accessToken" in response_json:
                self.token = "Bearer " + response_json["accessToken"]
                self.update_info()
                print(f"[登录] {self.username} 成功")
                return True
            self.last_error = "login.failed: {}".format(response_json.get('message', '未知错误'))
            print(f"[登录] {self.username} 失败: {response_json.get('message', '未知错误')}")
        except Exception as e:
            self.last_error = "login.exception: {}".format(e)
            print(f"[登录] {self.username} 异常: {e}")
        return False

def create_players_from_json(json_file_path, usernames=None):#这个函数用来遍历创造PLayer实体
    """
    从JSON文件的accounts字段中创建Player对象列表

    Args:
        json_file_path: JSON文件路径
        usernames: 可选的账号 id 集合；给出时只创建这些账号（避免逐个账号发起网络请求）

    Returns:
        Player对象列表
    """
    wanted = None if usernames is None else {str(u) for u in usernames}

    with open(resolve_path(json_file_path), "r", encoding="utf-8") as file:
        data = json.load(file)

    players = []

    # 获取accounts字典
    accounts = data.get("accounts", {})

    # 遍历accounts字典
    for account_id, account_info in accounts.items():
        # 检查是否是有效的账号信息（跳过balance和userType这些非账号字段）
        if isinstance(account_info, dict) and "password" in account_info:
            if wanted is not None and str(account_id) not in wanted:
                continue
            player = PlayerXiangBao(account_id)
            players.append(player)

    return players
def award(players):
    """手动签到调度：按顺序尝试每个账号，遇到 IP 限制错误码时停止。"""
    stats = {"total": 0, "success": 0, "already": 0, "ip_limit": 0, "other": 0}
    for i, player in enumerate(players, 1):
        result = player.award()
        stats["total"] += 1
        print(f"  [{i}] {player.username} | 余额:{player.balance} | 类型:{player.userType}")
        if isinstance(result, dict):
            ec_raw = result.get("errorCode")
            ec = str(ec_raw).replace("\\_", "_") if ec_raw else ""
            if not ec:
                stats["success"] += 1
            elif ec in AWARD_ALREADY_CODES:
                stats["already"] += 1
            elif ec in AWARD_IP_LIMIT_CODES:
                stats["ip_limit"] += 1
                print(f"[签到] 服务器返回 {ec}，停止签到（已尝试 {i} 个账号）")
                break
            else:
                stats["other"] += 1
        elif result is None:
            stats["other"] += 1
    print(f"[统计] 尝试:{stats['total']} 成功:{stats['success']} 已签到:{stats['already']} IP限制:{stats['ip_limit']} 其它:{stats['other']}")
    return stats


def _today_str():
    return time.strftime("%Y-%m-%d")


def _prune_award_logs(keep_days=AWARD_LOG_KEEP_DAYS):
    """签到明细/原始响应日志按日期文件保存，仅保留最近 keep_days 天。"""
    cutoff = datetime.now() - timedelta(days=keep_days)
    for log_dir in (AWARD_LOG_DIR, RAW_LOG_DIR):
        try:
            os.makedirs(log_dir, exist_ok=True)
            for name in os.listdir(log_dir):
                if not name.endswith(".jsonl"):
                    continue
                stem = name[:-6]
                if stem.startswith("manual_"):
                    stem = stem[len("manual_"):]
                try:
                    day = datetime.strptime(stem, "%Y-%m-%d")
                except ValueError:
                    continue
                if day < cutoff:
                    os.remove(os.path.join(log_dir, name))
        except Exception as exc:
            print("[每日签到] 清理日志失败 {}: {}".format(log_dir, exc))


def _append_award_log(entry):
    try:
        os.makedirs(AWARD_LOG_DIR, exist_ok=True)
        path = os.path.join(AWARD_LOG_DIR, entry["date"] + ".jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        print("[每日签到] 写日志失败: {}".format(exc))


def _append_raw_award_log(entry):
    """完整保留签到接口返回（含加密原文），供账号异常/误判排查。"""
    try:
        os.makedirs(RAW_LOG_DIR, exist_ok=True)
        path = os.path.join(RAW_LOG_DIR, entry["date"] + ".jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        print("[每日签到] 写原始响应失败: {}".format(exc))


def _sync_data0(data_file=DEFAULT_DATA_FILE):
    """同步 data_0.json：只保留账号、密码、余额，跟随签到更新。"""
    with _DATA_LOCK:
        try:
            data = read_data(data_file)
        except Exception as exc:
            print("[香包] 读取 data.json 失败，跳过 data_0 同步: {}".format(exc))
            return
        payload = {}
        for aid, info in (data.get("accounts") or {}).items():
            if isinstance(info, dict) and "password" in info:
                payload[str(aid)] = {
                    "password": info.get("password", ""),
                    "balance": info.get("balance"),
                }
        path = os.path.join(os.path.dirname(resolve_path(data_file)), "data_0.json")
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=4)
            os.replace(tmp, path)
        except Exception as exc:
            print("[香包] 写入 data_0.json 失败: {}".format(exc))


def _mark_account(data_file, account_id, **fields):
    """重新读取后更新账号标记，避免覆盖 Player.update_info 刚写入的 token/balance。"""
    with _DATA_LOCK:
        try:
            data = read_data(data_file)
            acc = (data.get("accounts") or {}).get(str(account_id))
            if not isinstance(acc, dict):
                return
            acc.update(fields)
            save_data(data, data_file)
            _sync_data0(data_file)
        except Exception as exc:
            print("[每日签到] 标记账号失败 {}: {}".format(account_id, exc))


def _update_award_state(data_file, today, success=None, ip_limit=None):
    """持久化当日签到成功数，跨进程共享，防止多轮调度超过每 IP 3 次限制。"""
    with _DATA_LOCK:
        try:
            data = read_data(data_file)
            state = data.get("award_state") or {}
            if state.get("date") != today:
                state = {"date": today, "success": 0, "ip_limit": False}
            if success is not None:
                state["success"] = int(success)
            if ip_limit is not None:
                state["ip_limit"] = bool(ip_limit)
            state["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            data["award_state"] = state
            save_data(data, data_file)
        except Exception as exc:
            print("[每日签到] 写入当日状态失败: {}".format(exc))


def _build_award_report(result):
    stats = result.get("stats") or {}
    lines = [
        "【香包签到】{}".format(result.get("date")),
        "目标 {} | 成功 {} | 存疑 {} | 暂停 {} | 已签到 {} | 失败 {} | IP限制 {} | 今日已签 {} 个 | 今日IP成功 {}/{}".format(
            result.get("requested"), stats.get("success", 0),
            stats.get("suspicious", 0), stats.get("suspended", 0),
            stats.get("already", 0), stats.get("other", 0),
            "是" if result.get("ip_limited") else "否",
            stats.get("signed_today", 0),
            result.get("ip_success_today", 0),
            result.get("ip_daily_limit", 3)),
    ]
    if result.get("suspended"):
        lines.append("已暂停账号: " + ", ".join(str(a) for a in result["suspended"]))
    if result.get("error") == "ip_limit_reached_today":
        lines.append("今日 IP 签到成功数已达上限（{}/{}），本次不再尝试".format(
            result.get("ip_success_today", 0), result.get("ip_daily_limit", 3)))
    elif result.get("error"):
        lines.append("错误: {}".format(result["error"]))
    for d in result.get("details") or []:
        kind = d.get("result")
        before = d.get("balance_before")
        after = d.get("balance")
        balance_text = "余额 {}".format(after)
        if before is not None and after is not None:
            balance_text = "余额 {} -> {}".format(before, after)
        if kind == "success":
            lines.append("[成功] {} / {} | {}".format(
                d["account"], d["password"], balance_text))
        elif kind == "already":
            lines.append("[已签到] {} / {} | {}".format(
                d["account"], d["password"], balance_text))
        elif kind == "suspicious":
            lines.append("[存疑] {} / {} | {} | {}".format(
                d["account"], d["password"], balance_text,
                d.get("message") or d.get("errorCode") or ""))
        elif kind == "suspended":
            lines.append("[暂停] {} / {} | {} | {}".format(
                d["account"], d["password"], balance_text,
                d.get("message") or d.get("errorCode") or ""))
        elif kind == "ip_limit":
            lines.append("[IP限制] {} / {} | {}".format(
                d["account"], d["password"], balance_text))
        else:
            lines.append("[失败] {} / {} | {} | {} {}".format(
                d["account"], d["password"], balance_text,
                d.get("errorCode") or "", d.get("message") or ""))
    return "\n".join(lines)


def daily_random_award(count=3, data_file=DEFAULT_DATA_FILE, max_attempts=None,
                       usernames=None, ip_daily_limit=3, priority_accounts=None):
    """每日签到：以「今日已签账号数 >= count」为目标，失败账号做标记并继续尝试。

    - 今日状态以服务端 /signIn/list 的 today.received 为准；
    - award_state 持久化当日成功数，跨进程硬性限制每 IP 每日最多 ip_daily_limit 次；
    - 命中 IP 限制错误码立即停止；
    - 每次尝试写 data/香包/award_logs/<date>.jsonl，保留 14 天；
    - 返回 details（含账号、密码、余额）与 report_text，供 bot 私聊自报。
    """
    today = _today_str()
    result = {
        "date": today,
        "requested": count,
        "picked": [],
        "stats": {"total": 0, "success": 0, "already": 0,
                  "ip_limit": 0, "other": 0, "suspicious": 0,
                  "suspended": 0, "signed_today": 0},
        "details": [],
        "suspended": [],
        "ip_limited": False,
        "error": "",
        "report_text": "",
        "ip_success_today": 0,
        "ip_daily_limit": ip_daily_limit,
    }
    _prune_award_logs()

    try:
        data = read_data(data_file)
    except Exception as exc:
        result["error"] = "read_data_failed: {}".format(exc)
        result["report_text"] = _build_award_report(result)
        return result

    accounts = data.get("accounts", {}) or {}
    award_state = data.get("award_state") or {}
    if award_state.get("date") != today:
        award_state = {"date": today, "success": 0, "ip_limit": False}
        _update_award_state(data_file, today, success=0, ip_limit=False)
    success_today = int(award_state.get("success") or 0)
    result["ip_success_today"] = success_today
    if award_state.get("ip_limit") or success_today >= ip_daily_limit:
        result["ip_limited"] = True
        result["error"] = "ip_limit_reached_today"
        _sync_data0(data_file)
        result["report_text"] = _build_award_report(result)
        print("[每日签到] 今日 IP 成功数已达上限 {}/{}，跳过".format(
            success_today, ip_daily_limit))
        return result

    valid = [str(aid) for aid, info in accounts.items()
             if isinstance(info, dict) and "password" in info]
    if usernames is not None:
        wanted = {str(u) for u in usernames}
        valid = [aid for aid in valid if aid in wanted]
    suspended_existing = [aid for aid in valid if accounts[aid].get("award_suspended")]
    result["suspended"] = suspended_existing
    active = [aid for aid in valid if aid not in suspended_existing]
    if not active:
        result["error"] = "all_suspended" if suspended_existing else "no_accounts"
        _sync_data0(data_file)
        result["report_text"] = _build_award_report(result)
        if suspended_existing:
            print("[每日签到] 账号均已暂停，跳过: {}".format(suspended_existing))
        else:
            print("[每日签到] 没有可用账号，跳过")
        return result

    # 本地 signed_today 必须带同日 signed_date 才可信，否则历史标记会永久排除账号
    unsigned = [aid for aid in active
                if not (accounts[aid].get("signed_today") and
                        accounts[aid].get("signed_date") == today)]
    pool = unsigned or active
    random.shuffle(pool)
    pool.sort(key=lambda aid: (
        int(accounts[aid].get("fail_streak") or 0),
        1 if accounts[aid].get("risk_controlled") else 0,
    ))
    priority = [str(a) for a in (priority_accounts or [])]
    if priority:
        first = [aid for aid in pool if aid in priority]
        rest = [aid for aid in pool if aid not in priority]
        pool = first + rest
    if max_attempts is None:
        max_attempts = max(count, min(len(pool), count + 3))
    pool = pool[:max_attempts]
    result["picked"] = pool

    stats = result["stats"]
    confirmed = 0
    for account_id in pool:
        if confirmed >= count:
            break
        if success_today >= ip_daily_limit:
            result["ip_limited"] = True
            break
        stats["total"] += 1
        password = str(accounts[account_id].get("password") or "")
        player = None
        try:
            players = create_players_from_json(data_file, usernames={account_id})
            player = players[0] if players else None
            if player is None:
                outcome = {"errorCode": "account.not_found", "message": "未创建角色"}
            elif not player.profile_ok:
                outcome = {"errorCode": "profile.failed",
                           "message": player.last_error or "资料获取失败"}
            elif player.signed_today:
                outcome = {"errorCode": "already.signed.in.today", "message": "今日已签到"}
            else:
                outcome = player.award()
        except Exception as exc:
            outcome = {"errorCode": "exception", "message": str(exc)}

        if outcome is None:
            outcome = {"errorCode": "no_response", "message": "无响应"}
        code = ""
        message = ""
        if isinstance(outcome, dict):
            raw = outcome.get("errorCode")
            code = str(raw).replace("\\_", "_") if raw else ""
            message = str(outcome.get("message") or "")

        balance = getattr(player, "balance", None)
        balance_before = getattr(player, "balance_before", None)
        balance_delta = (float(balance) - float(balance_before)
                         if balance is not None and balance_before is not None
                         else None)
        user_type = getattr(player, "userType", None)
        risk = getattr(player, "risk_controlled", None)

        if not code:
            kind = "success"
            stats["success"] += 1
            confirmed += 1
            success_today += 1
            _update_award_state(data_file, today, success=success_today)
            _mark_account(data_file, account_id,
                          signed_today=True, signed_date=today,
                          last_award_result="success", last_award_error="",
                          last_award_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          fail_streak=0)
        elif code in AWARD_ALREADY_CODES:
            kind = "already"
            stats["already"] += 1
            _mark_account(data_file, account_id,
                          signed_today=True, signed_date=today,
                          last_award_result="already", last_award_error="",
                          last_award_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          fail_streak=0)
        elif code == "reward.not.credited":
            # 服务端返回成功但余额未增加：疑似账号被限制/奖励未到账，不计入 3 次成功
            kind = "suspicious"
            stats["suspicious"] += 1
            success_today += 1  # 服务端已受理，按 IP 配额保守计数
            _update_award_state(data_file, today, success=success_today)
            fails = int(accounts[account_id].get("fail_streak") or 0) + 1
            _mark_account(data_file, account_id,
                          last_award_result="suspicious",
                          last_award_error="{} {}".format(code, message).strip(),
                          last_award_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          fail_streak=fails)
            print("[每日签到] {} 存疑: {} {}".format(account_id, code, message))
        elif code == "reward.frozen":
            # 奖励被风控冻结：暂停该账号后续打卡，需人工处理（如手机号认证）后恢复
            kind = "suspended"
            stats["suspended"] += 1
            success_today += 1  # 服务端已受理但冻结，按 IP 配额保守计数
            _update_award_state(data_file, today, success=success_today)
            fails = int(accounts[account_id].get("fail_streak") or 0) + 1
            now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _mark_account(data_file, account_id,
                          award_suspended=True,
                          award_suspend_reason="{} {}".format(code, message).strip(),
                          award_suspended_at=now_ts,
                          last_award_result="suspended",
                          last_award_error="{} {}".format(code, message).strip(),
                          last_award_at=now_ts,
                          fail_streak=fails)
            print("[每日签到] {} 已暂停: {} {}".format(account_id, code, message))
        elif code in AWARD_IP_LIMIT_CODES:
            kind = "ip_limit"
            stats["ip_limit"] += 1
            result["ip_limited"] = True
            _update_award_state(data_file, today, ip_limit=True)
            _mark_account(data_file, account_id,
                          last_award_result="ip_limit", last_award_error=code,
                          last_award_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        else:
            kind = "failed"
            stats["other"] += 1
            fails = int(accounts[account_id].get("fail_streak") or 0) + 1
            _mark_account(data_file, account_id,
                          last_award_result="failed",
                          last_award_error="{} {}".format(code, message).strip(),
                          last_award_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          fail_streak=fails)
            print("[每日签到] {} 失败: {} {}".format(account_id, code, message))

        detail = {
            "account": account_id,
            "password": password,
            "balance": balance,
            "balance_before": balance_before,
            "balanceDelta": balance_delta,
            "userType": user_type,
            "riskControlled": risk,
            "result": kind,
            "errorCode": code,
            "message": message,
        }
        result["details"].append(detail)
        _append_award_log({
            "date": today,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "account": account_id,
            "result": kind,
            "errorCode": code,
            "message": message,
            "balance": balance,
            "balance_before": balance_before,
            "balance_delta": balance_delta,
            "userType": user_type,
            "riskControlled": risk,
            "fail_streak": fails if kind in ("failed", "suspicious", "suspended") else 0,
            "confirmed": confirmed,
        })
        if kind == "ip_limit":
            print("[每日签到] 命中 IP 限制，停止本次签到")
            break

    stats["signed_today"] = confirmed
    result["ip_success_today"] = success_today
    _sync_data0(data_file)
    result["report_text"] = _build_award_report(result)
    print("[每日签到] 明细: {}".format(
        [{k: v for k, v in d.items() if k != "password"} for d in result["details"]]))
    return result


def get_video_url(videoId, players):
    try:
        data_all = read_data("../../data/香包/data.json")
    except Exception:
        data_all = read_data("data/香包/data.json")

    lock_less = data_all.get("lock_less", {})

    # 已解锁：用已解锁账号刷新 url
    if videoId in lock_less:
        username = lock_less[videoId][0]
        for player in players:
            if player.username == username:
                result = player.open_video(videoId)
                if result and result.get("playUrl"):
                    return result["playUrl"]
                return False
        return False

    # 未解锁：找余额够的账号解锁
    data_video = players[0].get_video_Info(videoId)
    if not data_video:
        return False
    price = data_video.get("price")
    if price is None:
        return False
    for player in players:
        try:
            if player.balance >= price:
                result = player.open_video(videoId)
                if result and result.get("playUrl"):
                    return result["playUrl"]
                return False
        except Exception as e:
            print(f"[get_video_url] player {player.username} failed: {e}")
            continue
    return False

if __name__ == "__main__":
    print(json.dumps(daily_random_award(3), ensure_ascii=False, indent=2))


# 模块导入时尝试应用 data/config.json 里的域名覆盖；失败保持默认域名，不影响导入。
try:
    load_api_base()
except Exception:
    pass
