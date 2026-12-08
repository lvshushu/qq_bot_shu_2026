import asyncio
import copy
import requests
import json
import threading
import os
class BaseService:
    def __init__(self, logger=None, send_timeout_sec=15):
        """
        这个服务用来暂时收录收发消息的函数
        """
        self.logger = logger
        self.send_timeout_sec = max(1, int(send_timeout_sec))
        self._file_locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.RLock()
        self._data_cache: dict[str, tuple[int, object]] = {}

    def _log(self, message, level="debug"):
        if not self.logger:
            return
        writer = getattr(self.logger, level, None)
        if writer:
            writer(message)

    def _get_lock(self, path: str) -> threading.RLock:
        """获取指定文件的线程锁（不存在则创建）"""
        with self._locks_guard:
            if path not in self._file_locks:
                self._file_locks[path] = threading.RLock()
            return self._file_locks[path]


    """存json（加锁 + 原子写入 + 更新缓存）"""
    def save_data(self, information_json, file):
        lock = self._get_lock(file)
        with lock:
            tmp_file = file + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(information_json, f, ensure_ascii=False, indent=4)
            os.replace(tmp_file, file)  # 原子替换，防止写一半崩溃
            try:
                self._data_cache[file] = (
                    os.stat(file).st_mtime_ns, copy.deepcopy(information_json))
            except OSError:
                self._data_cache.pop(file, None)

    """取json（加锁读 + mtime 缓存，返回独立副本）"""
    def read_data(self, file):
        lock = self._get_lock(file)
        with lock:
            try:
                mtime = os.stat(file).st_mtime_ns
            except OSError:
                self._data_cache.pop(file, None)
                with open(file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            cached = self._data_cache.get(file)
            if cached and cached[0] == mtime:
                return copy.deepcopy(cached[1])
            with open(file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self._data_cache[file] = (mtime, data)
            return copy.deepcopy(data)

    """制作图片消息链

    summary: 图片语义标签（可选，兼容旧调用）。协议端 SnowLuma 会在 image 段
    透传该字段，QQ 侧表现为图片的「摘要」文案（如「其实我喜欢你很久了」）。
    传空/None 时不写入该键，保持与旧版一致的报文结构。
    """
    def message_chain_make_image(self, file, summary=None):
        data = {"file": file}
        if summary:
            data["summary"] = str(summary)
        return [{"type": "image", "data": data}]

    def message_chain_add_image(self, message_chain, file, summary=None):
        data = {"file": file}
        if summary:
            data["summary"] = str(summary)
        message_chain.append({"type": "image", "data": data})
        return message_chain

    """制作纯文本的消息链"""
    def message_chain_make(self,text):
        message_chain = [{
            'type': 'text',
            'data': {
                'text': text
            }
        }]
        return message_chain

    def message_chain_make_wav(self,file):
        message_chain =[
        {
            "type": "record",
            "data": {
                "file": file

            }}]
        return message_chain

    """在消息链中添加@消息"""
    def message_chain_add_at(self,message_chain, target_id):
        message_chain.append({
            "type": "at",
            "data": {
                "qq": str(target_id)
            }
        })
        return message_chain

    """在消息链中添加文本消息"""
    def message_chain_add_text(self,message_chain, text):
        message_chain.append({
            "type": "text",
            "data": {
                "text": text
            }
        })
        return message_chain

    """在消息链中添加表情消息"""
    def message_chain_add_face(self,message_chain, id, num=1):
        for i in range(num):
            message_chain.append({
                "type": "face",
                "data": {
                    "id": id
                }
            })
        return message_chain

    """发送好友消息"""
    def sendmeassage_friend(self,qq, message_chain):  # 私聊
        a=requests.post('http://localhost:3000/send_private_msg', json={
            'user_id': int(qq),
            'message': message_chain
        }, timeout=self.send_timeout_sec)
        self._log("send_private_msg | %s" % a.json())

    def sendmessage_friend(self, qq, message_chain):
        """正确拼写的兼容别名；旧名 sendmeassage_friend 继续可用。"""
        return self.sendmeassage_friend(qq, message_chain)

    async def sendmeassage_friend_async(self, qq, message_chain):
        return await asyncio.to_thread(self.sendmeassage_friend, qq, message_chain)

    async def sendmessage_group_async(self, qq_group, message_chain):
        """异步非阻塞发送群消息，内部用线程池跑同步 requests"""
        return await asyncio.to_thread(
            self.sendmessage_group, qq_group, message_chain
        )

    def sendmessage_friend_zhuanfa(self,qq,messages_chain):
        a=requests.post('http://127.0.0.1:3000/send_private_forward_msg', json=messages_chain,
                        timeout=self.send_timeout_sec)
        self._log("send_private_forward_msg | %s" % a.json())
    """发送点赞"""
    def send_like(self, qq, times=10):
        a = requests.post('http://localhost:3000/send_like', json={
            'user_id': int(qq),
            'times': int(times)
        }, timeout=self.send_timeout_sec)
        return a.json()

    async def send_like_async(self, qq, times=10):
        return await asyncio.to_thread(self.send_like, qq, times)

    """发送群消息"""
    def sendmessage_group(self,qq_group, message_chain):  # 群聊

        a = requests.post('http://localhost:3000/send_group_msg', json={
            'group_id': int(qq_group),
            'message': message_chain
        }, timeout=self.send_timeout_sec)
        self._log("send_group_msg | %s" % a.json())

    def upload_group_file(self, group_id, file_path, name=None):
        """上传群文件到 OneBot HTTP API（端口 3000，无 token）"""
        import os as _os
        payload = {
            "group_id": int(group_id),
            "file": str(file_path),
            "name": name or _os.path.basename(str(file_path)),
        }
        try:
            resp = requests.post("http://127.0.0.1:3000/upload_group_file", json=payload, timeout=60)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            self._log("[BaseService] 上传群文件失败: %s" % e, "error")
            return None

    async def upload_group_file_async(self, group_id, file_path, name=None):
        return await asyncio.to_thread(self.upload_group_file, group_id, file_path, name)

    def call_action(self, action, payload=None, timeout=None):
        """调用 OneBot HTTP action；返回完整响应字典，不记录可能含 base64 的响应体。"""
        resp = requests.post(
            'http://127.0.0.1:3000/' + str(action),
            json=payload or {},
            timeout=timeout or self.send_timeout_sec,
        )
        body = resp.json()
        if not isinstance(body, dict):
            raise RuntimeError("OneBot action 返回非对象: %s" % action)
        return body

    def get_record(self, file=None, file_id=None, out_format=None, timeout=60):
        """取语音信息；传 out_format 时协议端会转码并返回 data.base64。"""
        payload = {}
        if file:
            payload["file"] = str(file)
        if file_id:
            payload["file_id"] = str(file_id)
        if out_format:
            payload["out_format"] = str(out_format)
        body = self.call_action("get_record", payload, timeout=timeout)
        if body.get("retcode") != 0:
            raise RuntimeError(body.get("wording") or body.get("message") or "get_record 失败")
        return body.get("data") or {}

    def get_group_list(self, timeout=15):
        body = self.call_action("get_group_list", {}, timeout=timeout)
        if body.get("retcode") != 0:
            raise RuntimeError(body.get("wording") or body.get("message") or "get_group_list 失败")
        return body.get("data") or []

    def send_group_record(self, group_id, file_url, timeout=60):
        body = self.call_action(
            "send_group_msg",
            {"group_id": int(group_id),
             "message": self.message_chain_make_wav(file_url)},
            timeout=timeout,
        )
        if body.get("retcode") != 0:
            raise RuntimeError(body.get("wording") or body.get("message") or "发送群语音失败")
        return body

    """[兼容过时] 发送群合并转发消息，新代码请用 send_forward_msg"""
    def send_group_forward_msg(self, qq_group, messages):
        """messages: list[dict] 每个是 OneBot node 结构 {type:node,data:{...}} 或 {name,uin,content}"""
        try:
            resp = requests.post('http://localhost:3000/send_group_forward_msg', json={
                'group_id': int(qq_group),
                'messages': messages
            }, timeout=60)
            self._log("send_group_forward_msg | %s" % resp.json())
            return resp.json()
        except Exception as e:
            self._log('[BaseService] 群合并转发失败: %s' % e, "error")
            return None

    def forward_node(self, name, uin, content_chain):
        """构造一个合并转发节点。content_chain 为消息链(list)"""
        return {
            'type': 'node',
            'data': {
                'name': str(name),
                'uin': str(uin),
                'content': content_chain
            }
        }

    # ============ 新版统一转发接口（推荐） ============
    def send_forward_msg(self, message_type, target_id, messages, source=None):
        """SnowLuma /send_forward_msg 统一封装（群/私聊自动路由+source标题）。
        message_type: 'group' | 'private'
        target_id: 群号 或 用户QQ
        messages: list[dict] 每项是 OneBot node 结构
        source: 卡片标题（可选）
        """
        body = {'message_type': message_type, 'messages': messages}
        if message_type == 'group':
            body['group_id'] = int(target_id)
        else:
            body['user_id'] = int(target_id)
        if source:
            body['source'] = source
            body['summary'] = source
            body['prompt'] = '[' + source + ']'
        try:
            resp = requests.post('http://localhost:3000/send_forward_msg', json=body, timeout=60)
            self._log("send_forward_msg | %s" % resp.json())
            return resp.json()
        except Exception as e:
            self._log('[BaseService] send_forward_msg 失败: %s' % e, "error")
            return None

    async def send_forward_msg_async(self, message_type, target_id, messages, source=None):
        return await asyncio.to_thread(
            self.send_forward_msg, message_type, target_id, messages, source)

    def make_node(self, name, uin, content_chain):
        """新版节点构造：官方字段 user_id/name/content（推荐）。"""
        return {
            'type': 'node',
            'data': {
                'name': str(name),
                'user_id': str(uin),
                'content': content_chain
            }
        }

    def make_node_nested(self, name, uin, inner_nodes):
        """嵌套节点：content 里放纯 {type:node} 段（实现两层嵌套）。
        inner_nodes: list[dict] 内层 node 段列表。
        """
        return {
            'type': 'node',
            'data': {
                'name': str(name),
                'user_id': str(uin),
                'content': inner_nodes
            }
        }
