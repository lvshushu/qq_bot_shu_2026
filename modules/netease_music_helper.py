"""
网易云点歌辅助模块
支持私聊和群聊
入口指令：点歌.关键词 / 数字选择 / 翻页 / 取消 / 点歌帮助
"""

import re
import time
from services.netease_cloud_service import NeteaseCloudService


class NeteaseMusicHelper:
    """网易云点歌状态管理器（支持私聊+群聊）"""

    TIMEOUT = 60
    PAGE_SIZE = 5
    BOT_MSG_PREFIX = "​"  # zero-width space, bot replies carry this prefix

    def __init__(self, base_service):
        self.b_s = base_service
        try:
            cfg = self.b_s.read_data("data/config.json")
            cookie = cfg.get("网易云cookie", "")
        except Exception:
            cookie = ""
        self.ncm = NeteaseCloudService(cookie=cookie)
        self._sessions = {}
        self._msg_dedup = {}

    def _key(self, chat_type, chat_id, user_id):
        if chat_type == "private":
            return f"p_{user_id}"
        return f"g_{chat_id}_{user_id}"

    def _get_session(self, key):
        sess = self._sessions.get(key)
        if sess and sess["expire"] > time.time():
            return sess
        if sess:
            del self._sessions[key]
        return None

    def _set_session(self, key, state, data=None):
        self._sessions[key] = {
            "state": state,
            "data": data,
            "expire": time.time() + self.TIMEOUT
        }

    def _clear_session(self, key):
        self._sessions.pop(key, None)

    def _send(self, chat_type, chat_id, text, mark_bot=True):
        """Send message. If mark_bot, prepend BOT_MSG_PREFIX so bot's own
        replies are ignored by handle() to avoid echo loop."""
        if mark_bot:
            text = self.BOT_MSG_PREFIX + text
        try:
            if chat_type == "private":
                self.b_s.sendmeassage_friend(int(chat_id), self.b_s.message_chain_make(text))
            else:
                self.b_s.sendmessage_group(int(chat_id), self.b_s.message_chain_make(text))
        except Exception as e:
            print(f"[NeteaseMusicHelper] send failed: {e}")

    def handle(self, chat_type, chat_id, user_id, raw_message):
        """Process message. Returns True if handled."""
        try:
            raw = str(raw_message)

            # Bot's own replies carry BOT_MSG_PREFIX. Strip prefix and
            # silently ignore to prevent echo loop. User messages won't have it.
            if raw.startswith(self.BOT_MSG_PREFIX):
                return True

            # Normalize: remove invisible/space chars
            raw = re.sub(r'[​‌‍⁠﻿　 \s]', '', raw)
            key = self._key(chat_type, chat_id, user_id)

            # dedup: LLOneBot may deliver same msg twice within 2s
            dedup_key = (key, raw)
            now = time.time()
            last_ts = self._msg_dedup.get(dedup_key)
            if last_ts and now - last_ts < 2.0:
                return True
            self._msg_dedup[dedup_key] = now
            if len(self._msg_dedup) > 200:
                self._msg_dedup = {k: v for k, v in self._msg_dedup.items() if now - v < 2.0}

            if raw in ("点歌帮助", "点歌菜单"):
                self._show_help(chat_type, chat_id)
                return True

            if raw == "登录状态":
                self._check_login(chat_type, chat_id)
                return True

            if raw == "取消":
                if self._get_session(key):
                    self._clear_session(key)
                    self._send(chat_type, chat_id, "已退出点歌流程")
                else:
                    self._send(chat_type, chat_id, "当前没有进行中的点歌")
                return True

            if "下一页" in raw or "上一页" in raw:
                sess = self._get_session(key)
                if sess and sess["state"] == "SELECTING":
                    return self._handle_page(chat_type, chat_id, key, raw, sess)
                return True

            sess = self._get_session(key)
            if sess and sess["state"] == "SELECTING":
                return self._handle_selection(chat_type, chat_id, key, raw, sess)

            if raw.startswith("点歌."):
                keyword = raw[3:].strip()
                if not keyword:
                    self._send(chat_type, chat_id, "请输入搜索关键词，如：点歌.周杰伦")
                    return True
                return self._start_search(chat_type, chat_id, key, keyword)

            if raw == "点歌":
                self._send(chat_type, chat_id, "请输入搜索关键词，格式：点歌.关键词")
                return True

            return False
        except Exception as e:
            print(f"[NeteaseMusicHelper] handle exception: {e}")
            return False

    def _check_login(self, chat_type, chat_id):
        try:
            result = self.ncm.login_status()
            data = result.get("data", result)
            account = data.get("account")
            profile = data.get("profile")
            if account:
                nickname = profile.get("nickname", "") if profile else ""
                uid = account.get("id", "")
                if nickname:
                    self._send(chat_type, chat_id, f"已登录：{nickname} (UID:{uid})")
                else:
                    self._send(chat_type, chat_id, f"已登录 (UID:{uid})")
            else:
                self._send(chat_type, chat_id, "未登录，请在后台登录网易云账号")
        except Exception as e:
            self._send(chat_type, chat_id, f"登录状态检查失败：{e}")

    def _show_help(self, chat_type, chat_id):
        text = (
            "【网易云点歌】\n"
            "1. 点歌.关键词 - 搜索歌曲\n"
            "2. 回复数字 - 选择歌曲\n"
            "3. 下一页/上一页 - 翻页\n"
            "4. 取消 - 退出\n"
            "5. 点歌帮助 - 帮助\n"
            "超时60秒自动退出"
        )
        self._send(chat_type, chat_id, text)

    def _start_search(self, chat_type, chat_id, key, keyword):
        self._send(chat_type, chat_id, f"正在搜索：{keyword}")
        result = self.ncm.search(keyword, limit=30, search_type=1)

        if result.get("code") != 200:
            self._send(chat_type, chat_id, f"搜索失败：{result.get('msg', result.get('message', '未知错误'))}")
            return True

        songs = result.get("result", {}).get("songs", [])
        if not songs:
            self._send(chat_type, chat_id, "未找到相关歌曲")
            return True

        song_list = []
        for song in songs:
            name = song.get("name", "未知")
            artists = "/".join(a.get("name", "") for a in song.get("artists", []))
            song_list.append({"id": song.get("id"), "name": name, "artists": artists})

        total_pages = (len(song_list) + self.PAGE_SIZE - 1) // self.PAGE_SIZE
        self._set_session(key, "SELECTING", {
            "songs": song_list,
            "page": 0,
            "total_pages": total_pages,
            "keyword": keyword
        })
        self._send(chat_type, chat_id, self._format_page(song_list, 0, total_pages, keyword))
        return True

    def _format_page(self, songs, page, total_pages, keyword):
        start = page * self.PAGE_SIZE
        end = start + self.PAGE_SIZE
        page_songs = songs[start:end]
        lines = [f"【{keyword}】第{page+1}/{total_pages}页"]
        for i, song in enumerate(page_songs, start + 1):
            lines.append(f"{i}. {song['name']} - {song['artists']}")
        lines.append("回复数字 | 下一页/上一页 | 取消")
        return "\n".join(lines)

    def _handle_page(self, chat_type, chat_id, key, raw, sess):
        data = sess["data"]
        if raw == "下一页" and data["page"] < data["total_pages"] - 1:
            data["page"] += 1
        elif raw == "上一页" and data["page"] > 0:
            data["page"] -= 1
        else:
            self._send(chat_type, chat_id, "已到边界")
            return True
        self._set_session(key, "SELECTING", data)
        self._send(chat_type, chat_id, self._format_page(data["songs"], data["page"], data["total_pages"], data["keyword"]))
        return True

    def _handle_selection(self, chat_type, chat_id, key, raw, sess):
        try:
            idx = int(raw) - 1
        except ValueError:
            self._send(chat_type, chat_id, "请输入有效数字")
            return True

        songs = sess["data"]["songs"]
        if idx < 0 or idx >= len(songs):
            self._send(chat_type, chat_id, f"请输入 1-{len(songs)}")
            return True

        song = songs[idx]
        self._send(chat_type, chat_id, f"获取中：{song['name']}")
        url_result = self.ncm.song_url_v1_302(str(song["id"]), level="lossless")

        if url_result.get("code") != 200:
            self._send(chat_type, chat_id, f"URL获取失败：{url_result.get('msg', '未知')}")
            self._clear_session(key)
            return True

        data_list = url_result.get("data", [])
        song_url = data_list[0].get("url") if data_list else None
        if not song_url:
            self._send(chat_type, chat_id, "暂无播放源")
            self._clear_session(key)
            return True

        self._send(chat_type, chat_id, f"{song['name']} - {song['artists']}\n{song_url}")
        self._clear_session(key)
        return True
