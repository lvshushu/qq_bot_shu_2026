# 在 modules/group/group_message.py 中
from base_plugin import BasePlugin
from core.feature_registry import FeatureRegistry, FeatureRoute, MessageContext
from module.RVC_AI.ai_read import generate_voice_async
from modules.dice_routes import handle_private_command
import asyncio
import hashlib
import os
from modules.netease_music_helper import NeteaseMusicHelper


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _file_url(path):
    p = str(path)
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    return "file://" + os.path.abspath(p).replace("\\", "/")


class PrivateMessagePlugin(BasePlugin):
    supported_keys = {"message_type": ["private"]}
    priority = 10
    plugin_name = "私聊消息处理器"

    def __init__(self, logger=None, base_service=None):
        super().__init__(logger, base_service)
        self._ncm_helper = None  # 懒加载
        self._fake_helper = None  # 造假功能懒加载
        self._voice_relay = None  # 语音变声转发懒加载
        self._registry = self._build_registry()

    def _build_registry(self):
        """显式注册私聊功能；priority 即原 if 链顺序。"""
        r = FeatureRegistry()
        r.register(FeatureRoute("dice_command", 5, handle_private_command))
        r.register(FeatureRoute("draw_ref", 10, self._route_draw_ref))
        r.register(FeatureRoute("netease", 20, self._route_netease))
        r.register(FeatureRoute(
            "ping", 40,
            lambda c: self._handle_ping(c.data, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "alias", 50,
            lambda c: self._handle_alias(
                c.data, c.user_id, c.bot_qq, c.raw_message,
                c.raw_message_list)))
        r.register(FeatureRoute(
            "func_switch", 60,
            lambda c: self._handle_func_switch(
                c.data, c.user_id, c.bot_qq, c.raw_message_list)))
        r.register(FeatureRoute(
            "qzone", 70,
            lambda c: self._handle_qzone(
                c.data, c.user_id, c.bot_qq, c.raw_message_list)))
        r.register(FeatureRoute(
            "menu", 80,
            lambda c: self._handle_menu(
                c.data, c.user_id, c.bot_qq, c.raw_message)))
        r.register(FeatureRoute(
            "voice_relay", 85,
            lambda c: self._handle_voice_relay(
                c.data, c.user_id, c.bot_qq, c.raw_message,
                c.raw_message_list)))
        r.register(FeatureRoute(
            "voice", 90,
            lambda c: self._handle_voice(
                c.data, c.user_id, c.bot_qq, c.raw_message_list)))
        r.register(FeatureRoute("fake_chat", 100, self._route_fake_chat))
        r.register(FeatureRoute(
            "draw", 110,
            lambda c: self._handle_draw(
                c.data, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "sticker", 120,
            lambda c: self._handle_sticker(
                c.data, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "meme", 130,
            lambda c: self._handle_meme(
                c.data, c.user_id, c.raw_message)))
        return r

    async def _route_draw_ref(self, ctx):
        return await self._handle_draw_ref(ctx.data, ctx.user_id)

    async def _route_netease(self, ctx):
        if self._ncm_helper is None:
            self._ncm_helper = NeteaseMusicHelper(self.b_s)
        return await asyncio.to_thread(
            self._ncm_helper.handle, "private", ctx.user_id,
            ctx.user_id, ctx.raw_message)

    async def _route_fake_chat(self, ctx):
        if self._fake_helper is None:
            from modules.fake_chat import FakeChatHelper
            self._fake_helper = FakeChatHelper(self.b_s)
        return await asyncio.to_thread(
            self._fake_helper.handle, "private", ctx.user_id, None,
            ctx.raw_message)

    async def process(self, data):
        """私聊消息分发：解析公共字段后按功能分发"""
        if self.logger:
            self.logger.debug("私聊消息 | user_id=%s | len=%s" % (
                data.get("user_id"), len(str(data.get("raw_message") or ""))))
        try:
            user_id = int(data["user_id"])
            raw_message = data.get("raw_message") or ""
            raw_message_list = raw_message.split(".")
        except KeyError as e:
            self.logger.exception(
                "私聊消息缺少必要字段 | user_id=%s | keys=%s"
                % (data.get("user_id"), list(data)), e)
            return False

        bot_qq = self._get_bot_qq()

        ctx = MessageContext(
            data=data, config={}, chat_type="private",
            chat_id=user_id, user_id=user_id, bot_qq=bot_qq,
            raw_message=raw_message, raw_message_list=raw_message_list,
            b_s=self.b_s, logger=self.logger)
        handled, route = await self._registry.dispatch(ctx)
        if handled and self.logger:
            self.logger.debug("私聊消息由 %s 认领" % route)
        return handled

    def _get_bot_qq(self):
        try:
            bot_cfg = self.b_s.read_data("data/config.json")
            return int(bot_cfg.get("bot_qq", 0))
        except Exception:
            return 0

    async def _handle_draw(self, data, user_id, raw_message):
        """\u79c1\u804a\u751f\u56fe\uff1a\u753b. \u5185\u5bb9"""
        from core.draw_cmd import strip_prefix
        is_cmd, _content, _mode = strip_prefix(raw_message)
        if not is_cmd:
            return False
        from core.draw_handler import submit_draw
        await submit_draw(self.b_s, self.logger, False, user_id, raw_message,
                          data=data, sender_id=user_id)
        return True

    async def _handle_draw_ref(self, data, user_id):
        """\u56fe\u751f\u56fe/\u56fe\u751f\u89c6\u9891\uff1a\u6536\u5230\u53c2\u8003\u56fe\u540e\u7ee7\u7eed\u4e0a\u4e00\u6761\u6307\u4ee4"""
        try:
            from core import draw_pending
            sess = draw_pending.consume(False, user_id, data)
            if not sess:
                return False
            from core.draw_handler import resume_pending
            await resume_pending(sess, data)
            return True
        except Exception:
            return False

    async def _handle_sticker(self, data, user_id, raw_message):
        """\u75af\u9f20\u8868\u60c5\u5305\uff1a\u8868\u60c5\u5305. \u60c5\u7eea"""
        try:
            from core.sticker import strip_prefix
            is_cmd, _rest = strip_prefix(raw_message)
        except Exception:
            return False
        if not is_cmd:
            return False
        from core.draw_handler import submit_sticker
        await submit_sticker(self.b_s, self.logger, False, user_id, raw_message,
                             data=data, sender_id=user_id)
        return True

    async def _handle_meme(self, data, user_id, raw_message):
        """梗图：头像模板合成（私聊用梗图.模板名，默认自己的头像）"""
        from core.meme import submit_meme
        return await submit_meme(self.b_s, self.logger, False, user_id,
                                 raw_message, data=data, sender_id=user_id)

    # ---------- ping ----------
    async def _handle_ping(self, data, user_id, raw_message):
        if raw_message != "ping":
            return False
        await self.b_s.sendmeassage_friend_async(int(data["user_id"]), self.b_s.message_chain_make("pong"))
        return True

    # ---------- 代号管理 ----------
    async def _handle_alias(self, data, user_id, bot_qq, raw_message, raw_message_list):
        """代号管理（仅 bot_qq）：代号.名字@群号 / 删除代号.名字"""
        if user_id != bot_qq:
            return False
        if raw_message_list[0] == "代号" and len(raw_message_list) > 1 and "@" in raw_message_list[1]:
            try:
                alias_name, gid_str = raw_message_list[1].rsplit("@", 1)
                gid = int(gid_str)
                alias = self.b_s.read_data("data/group/group_alias.json")
                alias[alias_name] = gid
                self.b_s.save_data(alias, "data/group/group_alias.json")
                await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"代号已设置: {alias_name} = {gid}"))
                return True
            except Exception as e:
                self.logger.exception(f"代号设置失败 | raw={raw_message}", e)
                await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make("格式: 代号.名字@群号"))
                return True

        if raw_message_list[0] == "代号列表":
            try:
                alias = self.b_s.read_data("data/group/group_alias.json")
                lines = ["群代号列表："]
                for name, gid in alias.items():
                    if str(name).startswith("_"):
                        continue
                    lines.append("- %s = %s" % (name, gid))
                if len(lines) == 1:
                    lines.append("（空）")
                await self.b_s.sendmeassage_friend_async(
                    int(user_id), self.b_s.message_chain_make("\n".join(lines)))
            except Exception as e:
                self.logger.exception(f"代号列表读取失败 | user_id={user_id}", e)
            return True

        if raw_message_list[0] == "删除代号" and len(raw_message_list) > 1:
            try:
                alias_name = raw_message_list[1]
                alias = self.b_s.read_data("data/group/group_alias.json")
                if alias_name in alias:
                    del alias[alias_name]
                    self.b_s.save_data(alias, "data/group/group_alias.json")
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"代号已删除: {alias_name}"))
                else:
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"代号不存在: {alias_name}"))
                return True
            except Exception as e:
                self.logger.exception(f"删除代号失败 | raw={raw_message}", e)
                return True
        return False

    # ---------- 功能开关（指定群号） ----------
    async def _handle_func_switch(self, data, user_id, bot_qq, raw_message_list):
        """功能开关（仅 bot_qq，指定群号，静默）"""
        if user_id != bot_qq:
            return False
        if raw_message_list[0] not in ("启用功能", "删除功能") or len(raw_message_list) <= 2:
            return False
        try:
            func_name = raw_message_list[1].strip()
            target_gid = int(raw_message_list[2])
            if func_name == "变声转发":
                await self.b_s.sendmeassage_friend_async(
                    int(user_id),
                    self.b_s.message_chain_make(
                        "变声转发只能在目标群启用：请在目标群发送 启用功能.变声转发"))
                return True
            config = self.b_s.read_data("data/group/config.json")
            funcs = config.get("功能", {})
            if func_name not in funcs:
                funcs[func_name] = []
            if raw_message_list[0] == "启用功能":
                if target_gid not in funcs[func_name]:
                    funcs[func_name].append(target_gid)
                    self.b_s.save_data(config, "data/group/config.json")
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"已启用 {func_name} @ {target_gid}"))
                else:
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"{target_gid} 已启用 {func_name}，无需重复"))
            else:
                if target_gid in funcs[func_name]:
                    funcs[func_name].remove(target_gid)
                    self.b_s.save_data(config, "data/group/config.json")
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"已删除 {func_name} @ {target_gid}"))
                else:
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"{target_gid} 未启用 {func_name}"))
            return True
        except Exception as e:
            self.logger.exception(f"功能开关失败 | raw={raw_message_list}", e)
            return True

    # ---------- 说说 / 素材群管理（仅 bot_qq） ----------
    async def _handle_qzone(self, data, user_id, bot_qq, raw_message_list):
        """说说功能的全部指令：解析与执行都在 services/qzone_commands.py。"""
        if user_id != bot_qq or not raw_message_list:
            return False
        try:
            from services.qzone_commands import handle as qzone_handle
        except Exception as e:
            self.logger.exception(f"说说指令模块加载失败 | user_id={user_id}", e)
            return False
        return await asyncio.to_thread(
            qzone_handle, raw_message_list, self.b_s, self.logger)
    # ---------- 菜单 ----------
    async def _handle_menu(self, data, user_id, bot_qq, raw_message):
        """鼠哥菜单（私聊） / 重新渲染菜单（仅 bot_qq）"""
        if raw_message == "鼠哥菜单":
            try:
                from services.menu_render import render_menu, send_menu_image
                from services.menu_def import build_menu
                from services.menu_summary import random_summary
                menu_cfg_p = self._menu_config()

                def _render_and_send():
                    img_path_p = render_menu(menu_cfg_p)
                    send_menu_image(
                        self.b_s, False, user_id, img_path_p,
                        summary=random_summary(menu_cfg_p.get("summaries")))

                await asyncio.to_thread(_render_and_send)
            except Exception as e:
                self.logger.exception(f"菜单渲染失败 | user_id={user_id}", e)
            return True

        if raw_message == "重新渲染菜单" and user_id == bot_qq:
            try:
                from services.menu_render import render_menu
                menu_cfg_p = self._menu_config()
                img_path_p = await asyncio.to_thread(render_menu, menu_cfg_p)
                await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"已重新生成菜单：{img_path_p}"))
            except Exception as e:
                self.logger.exception(f"重新渲染菜单失败", e)
            return True
        return False

    def _menu_config(self):
        """菜单结构：代码定义 + data/group/config.json 的 `菜单` 覆盖项。"""
        from services.menu_def import build_menu
        try:
            overrides = self.b_s.read_data("data/group/config.json").get("菜单", {})
        except Exception:
            overrides = {}
        try:
            voices = list(self.b_s.read_data("data/voice_config.json").keys())
        except Exception:
            voices = []
        return build_menu(voices=voices, overrides=overrides)

    # ---------- 语音变声转发 ----------
    async def _handle_voice_relay(self, data, user_id, bot_qq, raw_message,
                                  raw_message_list):
        if self._voice_relay is None:
            from services.voice_relay_service import VoiceRelayService
            self._voice_relay = VoiceRelayService(self.b_s, self.logger)
        if await self._voice_relay.handle_command(
                data, user_id, bot_qq, raw_message, raw_message_list):
            return True
        return await self._voice_relay.handle_record(data, user_id, bot_qq)

    # ---------- 语音 ----------
    async def _handle_voice(self, data, user_id, bot_qq, raw_message_list):
        """语音功能：私聊收语音 / 跨群发语音（仅 bot_qq）"""
        try:
            voice_configs = self.b_s.read_data("data/voice_config.json")
            group_alias = self.b_s.read_data("data/group/group_alias.json")
        except Exception:
            voice_configs = {}
            group_alias = {}

        for voice_name, voice_cfg in voice_configs.items():
            if raw_message_list[0] != voice_name:
                continue
            content_part = raw_message_list[1] if len(raw_message_list) > 1 else ""
            target_group = None
            text_part = content_part
            if "@" in content_part:
                text_part, alias = content_part.rsplit("@", 1)
                if alias in group_alias:
                    target_group = int(group_alias[alias])
                else:
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"未知群代号: {alias}"))
                    return True

            if target_group is not None and user_id != bot_qq:
                await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make("无权限跨群发语音"))
                return True

            try:
                await generate_voice_async(text_part, voice_cfg)
                safe_name = hashlib.md5(text_part.encode('utf-8')).hexdigest()
                wav_path = _file_url(os.path.join(
                    voice_cfg["output_dir"], f"{safe_name}.wav"))
                if target_group is not None:
                    await self.b_s.sendmessage_group_async(target_group, self.b_s.message_chain_make_wav(wav_path))
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make(f"已在群 {target_group} 发送语音"))
                else:
                    await self.b_s.sendmeassage_friend_async(int(user_id), self.b_s.message_chain_make_wav(wav_path))
            except Exception as e:
                self.logger.exception(f"语音生成失败 | voice_name={voice_name} | user_id={user_id} | text={text_part}", e)
            return True
        return False
