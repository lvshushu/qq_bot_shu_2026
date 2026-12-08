# -*- coding: utf-8 -*-
"""QQ 空间（说说）接口封装 —— 对应 SnowLuma 协议端的 9 个「空间」API。

文档：https://snowluma.github.io/zh/docs/api/qzone/send_qzone_msg
本机实测：OneBot HTTP API ``http://127.0.0.1:3000``，**无需 Bearer token**。

设计约定
    * 所有方法返回协议端原始响应 dict（含 status / retcode / data / message）；
    * **永不抛异常**，调用方用 ``is_ok(resp)`` 或 ``resp.get("retcode") == 0`` 判断；
    * 图片统一支持 ``file://`` / ``http://`` / ``base64://``，由协议端自动上传。
"""
import requests

DEFAULT_BASE = "http://127.0.0.1:3000"

# ugc_right 查看权限枚举
UGC_RIGHT_ALL = 1                 # 所有人可见
UGC_RIGHT_FRIEND = 4              # 好友可见
UGC_RIGHT_PARTIAL_VISIBLE = 16    # 部分好友可见（配合 target_uins）
UGC_RIGHT_PRIVATE = 64            # 仅自己可见
UGC_RIGHT_PARTIAL_INVISIBLE = 128  # 部分好友不可见（配合 target_uins）


def is_ok(body):
    """判断协议端响应是否成功。"""
    return isinstance(body, dict) and body.get("retcode") == 0


class QzoneService:
    """QQ 空间接口薄封装。"""

    def __init__(self, base_url=DEFAULT_BASE, timeout=60):
        self.base_url = (base_url or DEFAULT_BASE).rstrip("/")
        self.timeout = timeout

    # ---------- 底层 ----------
    def _call(self, action, payload=None):
        url = "{}/{}".format(self.base_url, action)
        try:
            resp = requests.post(url, json=payload or {}, timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001 - 网络异常统一转成失败响应
            return {"status": "failed", "retcode": -1, "data": None,
                    "message": "{}: {}".format(type(exc).__name__, exc)}
        try:
            body = resp.json()
        except ValueError:
            return {"status": "failed", "retcode": resp.status_code, "data": None,
                    "message": "non-json response: {}".format(resp.text[:200])}
        if not isinstance(body, dict):
            return {"status": "failed", "retcode": -1, "data": body,
                    "message": "unexpected response body"}
        return body

    # ---------- 发表 / 删除 ----------
    def send_msg(self, content, images=None, ugc_right=UGC_RIGHT_ALL, target_uins=None):
        """发表说说。content 必填；images 可选；ugc_right 见上方枚举。"""
        payload = {"content": content, "ugc_right": int(ugc_right)}
        if images:
            payload["images"] = list(images)
        if target_uins:
            payload["target_uins"] = [int(u) for u in target_uins]
        return self._call("send_qzone_msg", payload)

    def delete_msg(self, tid):
        """按 tid 删除一条说说。"""
        return self._call("delete_qzone_msg", {"tid": str(tid)})

    # ---------- 点赞 / 评论 ----------
    def like(self, tid, target_uin=None, abstime=0):
        payload = {"tid": str(tid)}
        if target_uin:
            payload["target_uin"] = int(target_uin)
        if abstime:
            payload["abstime"] = int(abstime)
        return self._call("like_qzone", payload)

    def unlike(self, tid, target_uin=None, abstime=0):
        payload = {"tid": str(tid)}
        if target_uin:
            payload["target_uin"] = int(target_uin)
        if abstime:
            payload["abstime"] = int(abstime)
        return self._call("unlike_qzone", payload)

    def comment(self, tid, content, images=None, target_uin=None):
        payload = {"tid": str(tid), "content": content}
        if images:
            payload["images"] = list(images)
        if target_uin:
            payload["target_uin"] = int(target_uin)
        return self._call("comment_qzone", payload)

    # ---------- 权限 / 黑名单 ----------
    def set_msg_right(self, tid, ugc_right, target_uins=None):
        payload = {"tid": str(tid), "ugc_right": int(ugc_right)}
        if target_uins:
            payload["target_uins"] = [int(u) for u in target_uins]
        return self._call("set_qzone_msg_right", payload)

    def set_ban(self, user_id, enable=True):
        return self._call("set_qzone_ban", {"user_id": int(user_id), "enable": bool(enable)})

    # ---------- 读取 ----------
    def get_msg_list(self, target_uin=None, pos=0, num=20):
        """取说说列表。target_uin 省略则取机器人自己。num 范围 1-100。"""
        payload = {"pos": int(pos), "num": max(1, min(100, int(num)))}
        if target_uin:
            payload["target_uin"] = int(target_uin)
        return self._call("get_qzone_msg_list", payload)

    def get_feeds(self, page_num=1, count=10):
        """取好友动态（page_num 仅首页可靠）。"""
        return self._call("get_qzone_feeds",
                          {"page_num": int(page_num), "count": max(1, min(50, int(count)))})

    # ---------- 便捷组合 ----------
    def latest_tid(self, target_uin=None):
        """回捞最新一条说说的 tid。

        文档未保证 send_qzone_msg 返回 tid（示例里 data 为 null），
        因此发表后用列表接口回捞，作为落库 tid 的兜底方案。
        """
        body = self.get_msg_list(target_uin=target_uin, pos=0, num=1)
        if not is_ok(body):
            return ""
        msglist = (body.get("data") or {}).get("msglist") or []
        if not msglist:
            return ""
        return str(msglist[0].get("tid") or "")
