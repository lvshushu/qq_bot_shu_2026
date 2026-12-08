# -*- coding: utf-8 -*-
"""造假群聊功能：造假群/造假私/造假极简。详见项目根 造假规范.md"""
import re

QQ_USER = "10000"          # 极简模式的伪造QQ（不存在）
DEFAULT_NAME = "QQ用户"


class FakeChatHelper:
    def __init__(self, b_s):
        self.b_s = b_s

    # ---------- 工具 ----------
    def _name_of(self, qq):
        """查 QQ 昵称，查不到返回 QQ用户"""
        try:
            r = self.b_s.read_data("data/group/group_alias.json")  # 触发read_data存在性
        except Exception:
            pass
        # 通过 OneBot get_stranger_info 查（可选，失败则默认）
        try:
            import requests
            resp = requests.post("http://localhost:3000/get_stranger_info", json={"user_id": int(qq)}, timeout=5)
            d = resp.json().get("data") or {}
            nm = d.get("nickname")
            if nm:
                return str(nm)
        except Exception:
            pass
        return DEFAULT_NAME if str(qq) == QQ_USER else str(qq)

    def _text_node(self, qq, name, msgs):
        segs = [{"type": "text", "data": {"text": m}} for m in msgs]
        return self.b_s.make_node(name, qq, segs) if hasattr(self.b_s, "make_node") else             {"type": "node", "data": {"name": str(name), "user_id": str(qq), "content": segs}}

    def _send(self, message_type, target_id, nodes, source):
        try:
            if hasattr(self.b_s, "send_forward_msg"):
                return self.b_s.send_forward_msg(message_type, target_id, nodes, source=source)
            if message_type == "group":
                return self.b_s.send_group_forward_msg(target_id, nodes)
            return self.b_s.sendmessage_friend_zhuanfa(target_id, {"user_id": int(target_id), "messages": nodes})
        except Exception as e:
            print("[FakeChat] send err", e)

    def _resolve_group(self, token):
        """@群号映射 或 @群号 -> 群号"""
        token = token.lstrip("@").strip()
        if token.isdigit():
            return int(token)
        try:
            alias = self.b_s.read_data("data/group/group_alias.json") or {}
            if token in alias:
                return int(alias[token])
        except Exception:
            pass
        return None

    # ---------- 主入口 ----------
    def handle(self, scope, user_id, group_id, raw_message):
        """scope: 'private'|'group'；返回 True=已处理"""
        msg = (raw_message or "").strip()
        # 全角标点/空格 -> 半角（兼容。．　：，）
        for a, b in (("。", "."), ("．", "."), ("　", " "), ("　", " "), ("：", ":"), ("，", ",")):
            msg = msg.replace(a, b)
        if not msg.startswith("造假"):
            return False

        # 造假极简.消息1 消息2 消息3
        if msg.startswith("造假极简."):
            body = msg[len("造假极简."):].strip()
            if "." in body:
                msgs = [x.strip() for x in body.split(".") if x.strip()]
            else:
                msgs = body.split()
            if not msgs:
                return True
            # 每条消息一个独立 node（QQ用户连发多条）
            nodes = [self._text_node(QQ_USER, DEFAULT_NAME, [m]) for m in msgs]
            if scope == "group":
                self._send("group", group_id, nodes, "聊天记录")
            else:
                self._send("private", user_id, nodes, "聊天记录")
            return True

        # 造假私.QQ号 说话人 消息1 消息2
        if msg.startswith("造假私."):
            body = msg[len("造假私."):].strip().split()
            if len(body) < 2:
                return True
            qq = body[0]
            name = body[1] if len(body) > 2 else self._name_of(qq)
            msgs = body[2:] if len(body) > 2 else body[1:]
            nodes = [self._text_node(qq, name, [m]) for m in msgs]
            self._send("private", user_id, nodes, "聊天记录")
            return True

        # 造假群.QQ号 说话人1 消息1 消息2  QQ号 说话人2 消息3 @群号映射
        if msg.startswith("造假群."):
            body = msg[len("造假群."):].strip()
            # 取末尾 @群号
            gid = None
            m = re.search(r"@(\S+)\s*$", body)
            if m:
                gid = self._resolve_group(m.group(1))
                body = body[:m.start()].strip()
            if gid is None:
                if scope == "group":
                    gid = group_id
                else:
                    return True  # 私聊触发必须带@
            # 双空格分发言人块
            blocks = re.split(r" {2,}", body)
            nodes = []
            for blk in blocks:
                parts = blk.split()
                if len(parts) < 2:
                    continue
                qq = parts[0]
                name = parts[1] if len(parts) > 2 else self._name_of(qq)
                msgs = parts[2:] if len(parts) > 2 else parts[1:]
                for m in msgs:
                    nodes.append(self._text_node(qq, name, [m]))
            if nodes:
                self._send("group", gid, nodes, "聊天记录")
            return True

        return False
