# 在 modules/group/group_message.py 中
from base_plugin import BasePlugin
from core.feature_registry import FeatureRegistry, FeatureRoute, MessageContext
from module.RVC_AI.ai_read import generate_voice_async
from modules.dice_routes import observe_group, handle_group_command
from datetime import datetime
import asyncio
import hashlib
import os
import random


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SENSITIVE_FEATURES = {"变声转发"}


def _file_url(path):
    p = str(path)
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    return "file://" + os.path.abspath(p).replace("\\", "/")


def _fetch_weather(req):
    """同步 HTTP 调用；由 handler 用 to_thread 执行，避免阻塞事件循环。"""
    import json
    import urllib.request
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


class GroupMessagePlugin(BasePlugin):
    supported_keys = {"message_type": ["group"]}
    priority = 10
    plugin_name = "群消息处理器"

    message_type = "group"

    def __init__(self, logger=None, base_service=None):
        super().__init__(logger, base_service)
        self._ncm_helper = None
        self._fake_helper = None  # 懒加载网易云点歌辅助器
        self._registry = self._build_registry()

    def _build_registry(self):
        """显式注册群消息功能；priority 即原 if 链顺序。"""
        r = FeatureRegistry()
        r.register(FeatureRoute("dice_observe", 0, observe_group))
        r.register(FeatureRoute("dice_command", 5, handle_group_command))
        r.register(FeatureRoute("draw_ref", 10, self._route_draw_ref))
        r.register(FeatureRoute("netease", 20, self._route_netease))
        r.register(FeatureRoute("fake_chat", 30, self._route_fake_chat))
        r.register(FeatureRoute(
            "func_switch", 40,
            lambda c: self._handle_func_switch(
                c.data, c.config, c.chat_id, c.user_id,
                c.raw_message, c.raw_message_list)))
        r.register(FeatureRoute(
            "enable_all", 50,
            lambda c: self._handle_enable_all(
                c.data, c.config, c.chat_id, c.raw_message,
                c.raw_message_list)))
        r.register(FeatureRoute(
            "disable_all", 60,
            lambda c: self._handle_disable_all(
                c.data, c.config, c.chat_id, c.raw_message,
                c.raw_message_list)))
        r.register(FeatureRoute(
            "wod", 70,
            lambda c: self._handle_wod(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "voice", 80,
            lambda c: self._handle_voice(
                c.data, c.config, c.chat_id, c.user_id,
                c.raw_message_list)))
        r.register(FeatureRoute(
            "fortune", 90,
            lambda c: self._handle_fortune(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "like", 100,
            lambda c: self._handle_like(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "meme", 110,
            lambda c: self._handle_meme(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "checkin", 120,
            lambda c: self._handle_checkin(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "menu", 130,
            lambda c: self._handle_menu(
                c.data, c.config, c.chat_id, c.raw_message)))
        r.register(FeatureRoute(
            "weather", 140,
            lambda c: self._handle_weather(
                c.data, c.config, c.chat_id, c.user_id,
                c.raw_message, c.raw_message_list)))
        r.register(FeatureRoute(
            "bilibili", 150,
            lambda c: self._handle_bilibili(
                c.data, c.config, c.chat_id, c.raw_message)))
        r.register(FeatureRoute(
            "bilibili_audio", 160,
            lambda c: self._handle_bilibili_audio(
                c.data, c.config, c.chat_id, c.raw_message)))
        r.register(FeatureRoute(
            "draw", 170,
            lambda c: self._handle_draw(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        r.register(FeatureRoute(
            "sticker", 180,
            lambda c: self._handle_sticker(
                c.data, c.config, c.chat_id, c.user_id, c.raw_message)))
        return r

    async def _route_draw_ref(self, ctx):
        return await self._handle_draw_ref(ctx.data, ctx.chat_id)

    async def _route_netease(self, ctx):
        if ctx.chat_id not in ctx.config.get("功能", {}).get("网易云点歌", []):
            return False
        if self._ncm_helper is None:
            from modules.netease_music_helper import NeteaseMusicHelper
            self._ncm_helper = NeteaseMusicHelper(self.b_s)
        return await asyncio.to_thread(
            self._ncm_helper.handle, "group", ctx.chat_id,
            ctx.user_id, ctx.raw_message)

    async def _route_fake_chat(self, ctx):
        if self._fake_helper is None:
            from modules.fake_chat import FakeChatHelper
            self._fake_helper = FakeChatHelper(self.b_s)
        return await asyncio.to_thread(
            self._fake_helper.handle, "group", ctx.user_id,
            ctx.chat_id, ctx.raw_message)

    async def process(self, data):
        """群消息分发：解析公共字段后按功能分发"""
        if self.logger:
            self.logger.debug("群消息 | group_id=%s | user_id=%s | len=%s" % (
                data.get("group_id"), data.get("user_id"),
                len(str(data.get("raw_message") or ""))))
        try:
            group_id = int(data["group_id"])
            sender_id = int(data["user_id"])
            raw_message = data["raw_message"]
            raw_message_list = raw_message.split(".")
        except KeyError as e:
            self.logger.exception(
                "群消息缺少必要字段 | group_id=%s | user_id=%s | keys=%s"
                % (data.get("group_id"), data.get("user_id"), list(data)), e)
            return False

        # 说说素材归档：只归档配置里的素材群；内部吞掉所有异常，绝不影响消息处理
        try:
            from services.group_archive import archive_group_message
            await asyncio.to_thread(archive_group_message, data, self.b_s)
        except Exception:
            pass

        config = self.b_s.read_data("data/group/config.json")

        ctx = MessageContext(
            data=data, config=config, chat_type="group",
            chat_id=group_id, user_id=sender_id,
            raw_message=raw_message, raw_message_list=raw_message_list,
            b_s=self.b_s, logger=self.logger)
        handled, route = await self._registry.dispatch(ctx)
        if handled and self.logger:
            self.logger.debug("群消息由 %s 认领" % route)
        return handled

    async def _handle_draw(self, data, config, group_id, sender_id, raw_message):
        """\u751f\u56fe\uff1a\u753b. \u5185\u5bb9"""
        from core.draw_cmd import strip_prefix
        is_cmd, _content, _mode = strip_prefix(raw_message)
        if not is_cmd:
            return False
        from core.draw_handler import submit_draw
        await submit_draw(self.b_s, self.logger, True, group_id, raw_message,
                          data=data, sender_id=sender_id)
        return True

    async def _handle_draw_ref(self, data, group_id):
        """\u56fe\u751f\u56fe/\u56fe\u751f\u89c6\u9891\uff1a\u6536\u5230\u53c2\u8003\u56fe\u540e\u7ee7\u7eed\u4e0a\u4e00\u6761\u6307\u4ee4"""
        try:
            from core import draw_pending
            sess = draw_pending.consume(True, group_id, data)
            if not sess:
                return False
            from core.draw_handler import resume_pending
            await resume_pending(sess, data)
            return True
        except Exception:
            return False

    async def _handle_sticker(self, data, config, group_id, sender_id, raw_message):
        """\u75af\u9f20\u8868\u60c5\u5305\uff1a\u8868\u60c5\u5305. \u60c5\u7eea"""
        try:
            from core.sticker import strip_prefix
            is_cmd, _rest = strip_prefix(raw_message)
        except Exception:
            return False
        if not is_cmd:
            return False
        from core.draw_handler import submit_sticker
        await submit_sticker(self.b_s, self.logger, True, group_id, raw_message,
                             data=data, sender_id=sender_id)
        return True

    async def _handle_meme(self, data, config, group_id, sender_id, raw_message):
        """梗图：头像模板合成（功能开关：梗图）"""
        if group_id not in config.get("功能", {}).get("梗图", []):
            return False
        from core.meme import submit_meme
        return await submit_meme(self.b_s, self.logger, True, group_id,
                                 raw_message, data=data, sender_id=sender_id)

    # ---------- 功能开关 ----------
    async def _handle_func_switch(self, data, config, group_id, sender_id, raw_message, raw_message_list):
        """启用/删除功能白名单（开放管理时所有用户可用）"""
        try:
            bot_cfg = self.b_s.read_data("data/config.json")
            bot_qq = int(bot_cfg.get("bot_qq", 0))
            open_manage = bool(bot_cfg.get("开放管理", False))
        except Exception:
            bot_qq = 0
            open_manage = False

        if not ((open_manage or sender_id == bot_qq) and raw_message_list[0] in ("启用功能", "删除功能")):
            return False

        try:
            func_name = raw_message_list[1].strip()
            if func_name in SENSITIVE_FEATURES and sender_id != bot_qq:
                return False
            funcs = config.get("功能", {})
            if func_name not in funcs:
                funcs[func_name] = []

            if raw_message_list[0] == "启用功能":
                if group_id not in funcs[func_name]:
                    funcs[func_name].append(group_id)
                    self.b_s.save_data(config, "data/group/config.json")
                    await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"已启用功能 {func_name}"))
                else:
                    await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"功能 {func_name} 已启用，无需重复添加"))
            else:  # 删除功能
                if group_id in funcs[func_name]:
                    funcs[func_name].remove(group_id)
                    self.b_s.save_data(config, "data/group/config.json")
                    await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"已删除功能 {func_name}"))
                else:
                    await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"本群未启用功能 {func_name}"))
            return True
        except Exception as e:
            self.logger.exception(f"功能开关失败 | group_id={group_id} | sender_id={sender_id} | raw={raw_message}", e)
            return False

    # ---------- 启用全部功能 ----------
    async def _handle_enable_all(self, data, config, group_id, raw_message, raw_message_list):
        """启用全部功能（当前群或指定群，去重）"""
        if not (raw_message == "启用全部功能" or (raw_message.startswith("启用全部功能.") and len(raw_message_list) > 1)):
            return False

        target_gid = raw_message_list[1] if len(raw_message_list) > 1 else str(group_id)
        try:
            target_gid = int(target_gid)
        except:
            target_gid = group_id

        funcs = config.get("功能", {})
        enabled = []
        skipped = []
        for fname, glist in funcs.items():
            if fname in SENSITIVE_FEATURES:
                if target_gid not in glist:
                    skipped.append(fname)
                continue
            if target_gid not in glist:
                glist.append(target_gid)
                enabled.append(fname)

        self.b_s.save_data(config, "data/group/config.json")
        if enabled:
            text = "已启用全部功能: " + "、".join(enabled)
            if skipped:
                text += "\n敏感功能需单独启用: " + "、".join(skipped)
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(text))
        elif skipped:
            await self.b_s.sendmessage_group_async(
                group_id,
                self.b_s.message_chain_make(
                    "没有可批量启用的功能；敏感功能需单独启用: " + "、".join(skipped)))
        else:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make("所有功能已启用，无需重复"))
        return True

    # ---------- 禁用全部功能 ----------
    async def _handle_disable_all(self, data, config, group_id, raw_message, raw_message_list):
        """禁用全部功能（当前群或指定群）"""
        if not (raw_message == "禁用全部功能" or (raw_message.startswith("禁用全部功能.") and len(raw_message_list) > 1)):
            return False

        target_gid = raw_message_list[1] if len(raw_message_list) > 1 else str(group_id)
        try:
            target_gid = int(target_gid)
        except:
            target_gid = group_id

        funcs = config.get("功能", {})
        disabled = []
        for fname, glist in funcs.items():
            if target_gid in glist:
                glist.remove(target_gid)
                disabled.append(fname)

        self.b_s.save_data(config, "data/group/config.json")
        if disabled:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"已禁用全部功能: " + "、".join(disabled)))
        else:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make("本群未启用任何功能"))
        return True

    # ---------- WoD 战报 ----------
    async def _handle_wod(self, data, config, group_id, sender_id, raw_message):
        """战报 / 战报 <序号|report_id> / 战报.列表 / 战报.状态"""
        if group_id not in config.get("功能", {}).get("WOD战报", []):
            return False
        text = (raw_message or "").strip()
        if not (text == "战报" or text.startswith("战报.") or text.startswith("战报 ")):
            return False
        import asyncio
        from services import wod_reporter
        await asyncio.to_thread(
            wod_reporter.handle_command,
            self.b_s, self.logger, True, group_id, text,
        )
        return True

    # ---------- 语音 ----------
    async def _handle_voice(self, data, config, group_id, sender_id, raw_message_list):
        """语音功能：从 voice_config 读取，按 voice_name 触发"""
        try:
            voice_configs = self.b_s.read_data("data/voice_config.json")
        except Exception:
            voice_configs = {}

        if group_id in config.get("功能", {}).get("七七说", []):
            for voice_name, voice_cfg in voice_configs.items():
                if len(raw_message_list) > 1 and raw_message_list[0] == voice_name:
                    try:
                        await generate_voice_async(raw_message_list[1], voice_cfg)
                        safe_name = hashlib.md5(raw_message_list[1].encode('utf-8')).hexdigest()
                        wav_path = _file_url(os.path.join(
                            voice_cfg["output_dir"], f"{safe_name}.wav"))
                        await self.b_s.sendmessage_group_async(
                            int(data["group_id"]),
                            self.b_s.message_chain_make_wav(wav_path)
                        )
                    except Exception as e:
                        self.logger.exception(
                            f"语音生成失败 | voice_name={voice_name} | group_id={group_id} | sender_id={sender_id} | text={raw_message_list[1] if len(raw_message_list)>1 else ''}", e
                        )
                    return True
        return False

    # ---------- 今日运势 ----------
    async def _handle_fortune(self, data, config, group_id, sender_id, raw_message):
        """今日运势（白名单控制，每天每人一次）"""
        if raw_message != "今日运势" or group_id not in config.get("功能", {}).get("今日运势", []):
            return False

        import hashlib, random as _random
        today = datetime.now().strftime("%Y-%m-%d")
        try:
            records = self.b_s.read_data("data/group/fortune/fortune_records.json")
        except Exception:
            records = {}
        if today not in records:
            records[today] = {}

        if str(sender_id) in records[today]:
            msg = []
            self.b_s.message_chain_add_at(msg, sender_id)
            self.b_s.message_chain_add_text(msg, " 今日已经问过运势了哦吱\n" + records[today][str(sender_id)])
            await self.b_s.sendmessage_group_async(group_id, msg)
            return True

        try:
            fortune_cfg = self.b_s.read_data("data/group/fortune/fortune_config.json")
        except Exception:
            fortune_cfg = {}

        levels = ["大吉", "吉", "中吉", "小吉", "末吉", "凶", "大凶"]
        seed_str = f"{today}_{sender_id}"
        seed = int(hashlib.md5(seed_str.encode()).hexdigest(), 16)
        _random.seed(seed)
        level = _random.choice(levels)
        items = fortune_cfg.get(level, [])
        if items:
            item = _random.choice(items)
        else:
            item = {"desc": "今天运势未知，建议躺平。", "yi": "休息", "ji": "折腾"}

        lucky_colors = ["橙色", "白色", "蓝色", "绿色", "灰色", "粉色"]
        lucky_num = _random.randint(1, 9)

        msg = []
        self.b_s.message_chain_add_at(msg, sender_id)
        self.b_s.message_chain_add_text(msg, f" 今日运势：{level}\n{item.get('desc','')}\n宜：{item.get('yi','无')}  忌：{item.get('ji','无')}\n幸运色：{_random.choice(lucky_colors)}  幸运数字：{lucky_num}")
        await self.b_s.sendmessage_group_async(group_id, msg)

        records[today][str(sender_id)] = f"今日运势：{level}\n{item.get('desc','')}\n宜：{item.get('yi','无')}  忌：{item.get('ji','无')}\n幸运色：{_random.choice(lucky_colors)}  幸运数字：{lucky_num}"
        self.b_s.save_data(records, "data/group/fortune/fortune_records.json")
        return True

    # ---------- 赞我 ----------
    async def _handle_like(self, data, config, group_id, sender_id, raw_message):
        """赞我功能（白名单控制，每天每人一次，bot 自己无效）"""
        if raw_message != "赞我" or group_id not in config.get("功能", {}).get("赞我", []):
            return False

        try:
            bot_cfg_like = self.b_s.read_data("data/config.json")
            bot_qq_like = int(bot_cfg_like.get("bot_qq", 0))
        except Exception:
            bot_qq_like = 0

        if sender_id != bot_qq_like:
            like_cfg = config.get("like_config", {})
            reply_success = like_cfg.get("reply_success", "鼠哥赞你了，记得回赞")
            reply_already = like_cfg.get("reply_already", "今天已经赞过了")
            times = like_cfg.get("times", 10)

            today = datetime.now().strftime("%Y-%m-%d")
            records = like_cfg.get("records", {})
            if today not in records:
                records[today] = []

            if sender_id in records[today]:
                await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(reply_already))
            else:
                try:
                    resp = await self.b_s.send_like_async(sender_id, times)
                    if resp.get("status") == "ok" and resp.get("retcode") == 0:
                        records[today].append(sender_id)
                        like_cfg["records"] = records
                        config["like_config"] = like_cfg
                        self.b_s.save_data(config, "data/group/config.json")
                        await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(reply_success))
                    else:
                        fail_msg = resp.get("wording") or resp.get("message") or "赞失败"
                        await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(fail_msg))
                except Exception as e:
                    self.logger.exception(f"赞我失败 | group_id={group_id} | sender_id={sender_id}", e)
        return True

    # ---------- 打卡 ----------
    async def _handle_checkin(self, data, config, group_id, sender_id, raw_message):
        """打卡功能：dol群用 dol.json，跑步群用 paobu.json（一份通用代码）"""
        if raw_message not in ("dk", "打卡"):
            return False

        # 群号 -> 文件 映射；由 data/group/config.json 的 打卡群 配置
        raw_map = config.get("打卡群") or {}
        file_map = {}
        if isinstance(raw_map, dict):
            for key, value in raw_map.items():
                try:
                    file_map[int(key)] = str(value)
                except (TypeError, ValueError):
                    pass
        if not file_map:
            return False
        if int(group_id) not in file_map:
            return False
        file_path = file_map[int(group_id)]

        try:
            paobudaka = self.b_s.read_data(file_path)
        except Exception as e:
            self.logger.exception(f"读取打卡文件失败 | group_id={group_id} | file={file_path}", e)
            paobudaka = {}

        now = datetime.now()
        year_str = str(now.year)
        month_str = str(now.month)
        if "打卡" not in paobudaka:
            paobudaka["打卡"] = {}
        if str(sender_id) not in paobudaka["打卡"]:
            paobudaka["打卡"][str(sender_id)] = {"all": 0, "years": {}}
        if year_str not in paobudaka["打卡"][str(sender_id)]:
            # 初始化年份（兼容 dol 的12月结构和 paobu 的简版）
            year_cfg = {"all": 0}
            for m in range(1, 13):
                year_cfg[str(m)] = [[], 0]
            paobudaka["打卡"][str(sender_id)][year_str] = year_cfg
        if month_str not in paobudaka["打卡"][str(sender_id)][year_str]:
            paobudaka["打卡"][str(sender_id)][year_str][month_str] = [[], 0]
        month_data = paobudaka["打卡"][str(sender_id)][year_str][month_str]
        if not isinstance(month_data, list) or len(month_data) < 2:
            paobudaka["打卡"][str(sender_id)][year_str][month_str] = [[], 0]
        if not isinstance(paobudaka["打卡"][str(sender_id)][year_str][month_str][0], list):
            paobudaka["打卡"][str(sender_id)][year_str][month_str][0] = []

        if now.day not in paobudaka["打卡"][str(sender_id)][year_str][month_str][0]:
            if_today = False
            paobudaka["打卡"][str(sender_id)][year_str][month_str][0].append(now.day)
            paobudaka["打卡"][str(sender_id)][year_str]["all"] += 1
            paobudaka["打卡"][str(sender_id)][year_str][month_str][1] += 1
            paobudaka["打卡"][str(sender_id)]["all"] += 1
        else:
            if_today = True
        self.b_s.save_data(paobudaka, file_path)

        # 反馈文本从 json 的 文本 字段读取
        text_cfg = paobudaka.get("文本", {})
        success_tpl = text_cfg.get("成功", "恭喜您打卡成功！您{month}月份撸了{md}天，今年共撸过{yd}天，累计撸过{ad}天，")
        already_tpl = text_cfg.get("已打卡", "今天已经打过卡啦！您{month}月份撸了{md}天，今年共撸过{yd}天，累计撸过{ad}天，")
        md = str(paobudaka["打卡"][str(sender_id)][year_str][month_str][1])
        yd = str(paobudaka["打卡"][str(sender_id)][year_str]["all"])
        ad = str(paobudaka["打卡"][str(sender_id)]["all"])

        message_chain = []
        self.b_s.message_chain_add_at(message_chain, int(sender_id))
        self.b_s.message_chain_add_text(message_chain, " ")
        self.b_s.message_chain_add_face(message_chain, 99, 3)
        if not if_today:
            tpl = success_tpl
        else:
            tpl = already_tpl
        msg_text = tpl.replace("{month}", month_str).replace("{md}", md).replace("{yd}", yd).replace("{ad}", ad)
        self.b_s.message_chain_add_text(message_chain, msg_text)
        if paobudaka.get("鼓励"):
            self.b_s.message_chain_add_text(message_chain, random.choice(paobudaka["鼓励"]))
        self.b_s.message_chain_add_face(message_chain, 63, 3)
        await self.b_s.sendmessage_group_async(group_id, message_chain)
        return True

    async def _handle_menu(self, data, config, group_id, raw_message):
        """鼠哥菜单：渲染总览图（暗色）并发送，附图随机整活 summary"""
        if raw_message != "鼠哥菜单":
            return False
        try:
            from services.menu_render import render_menu, send_menu_image
            from services.menu_def import build_menu
            from services.menu_summary import random_summary
            menu_cfg = build_menu(voices=self._voice_names(),
                                  overrides=config.get("菜单", {}))

            def _render_and_send():
                img_path = render_menu(menu_cfg)
                send_menu_image(self.b_s, True, group_id, img_path,
                                summary=random_summary(menu_cfg.get("summaries")))

            await asyncio.to_thread(_render_and_send)
        except Exception as e:
            self.logger.exception(f"菜单渲染失败 | group_id={group_id}", e)
        return True

    def _voice_names(self):
        """data/voice_config.json 里的音色名（菜单语音分组用）。"""
        try:
            return list(self.b_s.read_data("data/voice_config.json").keys())
        except Exception:
            return []

    # ---------- 天气 ----------
    async def _handle_weather(self, data, config, group_id, sender_id, raw_message, raw_message_list):
        """天气查询（默认北碚，可指定城市，白名单控制）"""
        if not (raw_message == "天气" or (raw_message.startswith("天气.") and len(raw_message_list) > 1)):
            return False
        if group_id not in config.get("功能", {}).get("天气", []):
            return False

        city = raw_message_list[1] if len(raw_message_list) > 1 else "北碚"
        try:
            import urllib.request, urllib.parse, urllib.error
            url = "https://uapis.cn/api/v1/misc/weather?" + urllib.parse.urlencode({"city": city, "lang": "zh"})
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            wdata = await asyncio.to_thread(_fetch_weather, req)

            if not wdata.get("weather"):
                msg = []
                self.b_s.message_chain_add_at(msg, sender_id)
                self.b_s.message_chain_add_text(msg, f" 未找到「{city}」的天气信息，请检查城市名称")
                await self.b_s.sendmessage_group_async(group_id, msg)
                return True

            district = wdata.get("district", "")
            city_name = wdata.get("city", "")
            if district:
                location = district
            elif city_name:
                location = city_name
            else:
                location = city

            msg = []
            self.b_s.message_chain_add_at(msg, sender_id)
            text = f"  {location}天气\n"
            text += f"天气：{wdata.get('weather', '未知')}\n"
            text += f"温度：{wdata.get('temperature', '?')}℃\n"
            text += f"风向：{wdata.get('wind_direction', '?')} {wdata.get('wind_power', '?')}\n"
            text += f"湿度：{wdata.get('humidity', '?')}%\n"
            text += f"更新：{wdata.get('report_time', '?')}\n"
            alerts = wdata.get('alerts', [])
            if alerts:
                for a in alerts:
                    text += f"⚠️ {a.get('title', '预警')}：{a.get('text', '')}\n"
            self.b_s.message_chain_add_text(msg, text)
            await self.b_s.sendmessage_group_async(group_id, msg)
        except urllib.error.HTTPError:
            msg = []
            self.b_s.message_chain_add_at(msg, sender_id)
            self.b_s.message_chain_add_text(msg, f" 未找到「{city}」，该地区不存在")
            await self.b_s.sendmessage_group_async(group_id, msg)
        except Exception as e:
            self.logger.exception(f"天气查询失败 | city={city}", e)
        return True

    # ---------- B站解析 ----------
    async def _handle_bilibili(self, data, config, group_id, raw_message):
        """B站视频解析：解析.BV号 或 解析.链接"""
        if not raw_message.startswith("解析."):
            return False
        if group_id not in config.get("功能", {}).get("B站解析", []):
            return False
        input_text = raw_message[3:]  # 去掉 "解析."，保留完整链接或 BV 号
        if not input_text:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make("用法：解析.BV号 或 解析.链接"))
            return True
        try:
            from services.bilibili_service import extract_bvid, get_video_info, get_video_streams
            bot_cfg = self.b_s.read_data("data/config.json")
            trunc_len = int(bot_cfg.get("B站简介截断", 60))
            bvid = extract_bvid(input_text)
            info = await asyncio.to_thread(get_video_info, bvid)
            cid = info.get("cid", 0)
            streams = await asyncio.to_thread(get_video_streams, bvid, cid) if cid else {}
            video_url = streams.get("video_url", "") or "无"
            audio_url = streams.get("audio_url", "") or "无"
            title = info.get("title", "未知")
            owner = info.get("owner", {}).get("name", "未知")
            duration = info.get("duration", 0)
            desc = info.get("desc", "无") or "无"
            stat = info.get("stat", {})
            view = stat.get("view", 0)
            like = stat.get("like", 0)
            cover = info.get("pic", "")
            m, s = divmod(duration, 60)
            duration_str = f"{m}分{s}秒" if m else f"{s}秒"
            desc_display = desc if len(desc) <= trunc_len else desc[:trunc_len] + "..."
            msg = (
                f"标题：{title}\n"
                f"UP主：{owner}\n"
                f"时长：{duration_str}\n"
                f"播放：{view}  点赞：{like}\n"
                f"简介：{desc_display}\n"
                f"视频网址：{video_url}\n"
                f"音频网址：{audio_url}"
            )
            chain = self.b_s.message_chain_make(msg)
            if cover:
                chain = self.b_s.message_chain_add_image(chain, cover)
            await self.b_s.sendmessage_group_async(group_id, chain)
        except Exception as e:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"解析失败：{e}"))
        return True

    # ---------- B站音频解析 ----------
    async def _handle_bilibili_audio(self, data, config, group_id, raw_message):
        """B站音频解析：解析音频.BV号 或 解析音频.链接，下载 m4a 转 mp3 后上传群文件"""
        if not raw_message.startswith("解析音频."):
            return False
        if group_id not in config.get("功能", {}).get("B站解析", []):
            return False
        input_text = raw_message[5:]  # 去掉 "解析音频."
        if not input_text:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make("用法：解析音频.BV号 或 解析音频.链接"))
            return True
        try:
            from services.bilibili_service import extract_bvid, extract_page_index, get_video_info, get_video_streams, download_audio_to_mp3
            bvid = extract_bvid(input_text)
            info = await asyncio.to_thread(get_video_info, bvid)
            page_index = extract_page_index(input_text)
            pages = info.get("pages", [])
            if pages and 1 <= page_index <= len(pages):
                page = pages[page_index - 1]
                cid = page.get("cid", 0)
                part = page.get("part", "")
            else:
                cid = info.get("cid", 0)
                part = ""
            title = info.get("title", bvid)
            if part:
                title = f"{title}_P{page_index}_{part}"
            streams = await asyncio.to_thread(get_video_streams, bvid, cid) if cid else {}
            audio_url = streams.get("audio_url", "") if streams else ""
            if not audio_url:
                await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make("未获取到音频地址"))
                return True
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"正在下载并转码：{title}"))
            mp3_path = await asyncio.to_thread(download_audio_to_mp3, audio_url, title)
            result = await self.b_s.upload_group_file_async(group_id, mp3_path, name=title + ".mp3")
            if result and result.get("retcode") == 0:
                await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"音频已上传：{title}.mp3"))
            else:
                await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"上传失败：{result}"))
        except Exception as e:
            await self.b_s.sendmessage_group_async(group_id, self.b_s.message_chain_make(f"音频解析失败：{e}"))
        return True
