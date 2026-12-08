import asyncio
import json
import os

try:
    import requests  # noqa: F401  (base_service 依赖)
    import websockets
    from websockets.exceptions import ConnectionClosed
except ImportError as _exc:
    print("=" * 64)
    print("[启动失败] 缺少 Python 依赖：%s" % _exc)
    print("  处理：双击 启动.bat 自动安装，或在项目目录执行：")
    print("    python bootstrap.py --setup")
    print("=" * 64)
    raise SystemExit(1)

import bootstrap
from plugin_loader import PluginLoader
from services.base_service import BaseService
from services.log_service import LogService

class BotCore:
    def __init__(self):
        notes = bootstrap.ensure_data_files()
        self.bot_config = self.load_config()
        self.logger = LogService(self.bot_config['logging'])  # 只创建一次
        net_cfg = self.bot_config.get("network") or {}
        base_service = BaseService(
            logger=self.logger,
            send_timeout_sec=net_cfg.get("send_timeout_sec", 15),
        )  # 只创建一次
        self.plugin_loader = PluginLoader(modules_dir="modules",
        logger=self.logger,              # 传入共享logger
        base_service=base_service  ) # 传入共享base_service
        self._tasks = set()
        self._msg_sem = None

        if os.environ.get("QQBOT_BOOTSTRAPPED") != "1":
            for note in notes:
                print("[配置] %s" % note)
            bootstrap.print_startup_hints(self.bot_config)


    def load_config(self):
        path = "data/config.json"
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            bootstrap.ensure_data_files()
            try:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                print("=" * 64)
                print("[启动失败] 找不到配置文件 %s，且自动生成失败。" % path)
                print("  处理：确认 data/config.example.json 存在，或重新解压分发包。")
                print("=" * 64)
                raise SystemExit(1)
        except json.JSONDecodeError as e:
            # bootstrap 通常已经备份并重建；保留兜底，避免直接崩溃
            backup = bootstrap._backup_broken(bootstrap.CONFIG_PATH)
            bootstrap._write_json(
                bootstrap.CONFIG_PATH,
                bootstrap._read_json(bootstrap.CONFIG_EXAMPLE))
            print("=" * 64)
            print("[配置] %s 不是合法 JSON（第 %d 行第 %d 列：%s）。"
                  % (path, e.lineno, e.colno, e.msg))
            print("  已备份原文件为 %s，并重新生成默认配置。" % backup.name)
            print("  如需保留原设置，请对照备份手动修改后重启。")
            print("=" * 64)
            with open(path, encoding="utf-8") as f:
                return json.load(f)

    def setup(self):
        """初始化插件系统"""
        self.plugin_loader.load_all()
        # print(f"已加载 {len(self.plugin_loader.plugins)} 个插件")
        # 启动说说定时调度（是否真正生效由 data/config.json 的 qzone 配置决定）
        try:
            from services.qzone_reporter import start_scheduler
            start_scheduler(self.plugin_loader.shared_base_service,
                            self.plugin_loader.shared_logger)
        except Exception as e:
            self.plugin_loader.shared_logger.exception("说说调度启动失败", e)
        # 启动 WoD 战报定时调度（是否真正生效由 data/config.json 的 wod.enable 决定）
        try:
            from services.wod_reporter import start_scheduler as start_wod_scheduler
            start_wod_scheduler(self.plugin_loader.shared_base_service,
                                self.plugin_loader.shared_logger)
        except Exception as e:
            self.plugin_loader.shared_logger.exception("WoD战报调度启动失败", e)

    @staticmethod
    def _msg_summary(data):
        """日志摘要：不落完整消息正文。"""
        kind = (data.get("message_type") or data.get("notice_type")
                or data.get("post_type") or "?")
        group_id = data.get("group_id") or "-"
        sender = data.get("sender") or {}
        user_id = data.get("user_id") or sender.get("user_id") or "-"
        raw = str(data.get("raw_message") or "")
        return "type=%s group=%s user=%s len=%s" % (
            kind, group_id, user_id, len(raw))

    async def process_message(self, data):
        """消息分发主逻辑"""
        self.logger.debug("收到消息 | %s" % self._msg_summary(data))
        priority_keys = ["message_type", "notice_type", "post_type"]

        for key in priority_keys:
            if key in data:
                plugin_class = self.plugin_loader.get_plugin(key, str(data[key]))
                if plugin_class:
                    try:
                        # 直接通过loader的shared服务创建实例
                        instance = self.plugin_loader.get_instance(plugin_class)
                        await instance.process(data)
                        return
                    except Exception as e:
                        self.plugin_loader.shared_logger.exception(
                            "插件执行失败 | 插件=%s | %s"
                            % (plugin_class.plugin_name,
                               self._msg_summary(data)), e
                        )

        # 无匹配插件
        self.plugin_loader.shared_logger.debug(
            "未找到处理插件 | %s" % self._msg_summary(data))

    def _spawn_message(self, data):
        """创建任务并持有引用，避免被 GC；并发由 _msg_sem 限制。"""
        task = asyncio.create_task(self._run_message(data))
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    async def _run_message(self, data):
        async with self._msg_sem:
            await self.process_message(data)

    def _task_done(self, task):
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            self.plugin_loader.shared_logger.exception(
                "消息任务未捕获异常", exc)

    def _discover_bot_qq(self):
        """首次登录协议端后自动识别机器人 QQ，省去手工填写。"""
        try:
            result = bootstrap.discover_bot_qq(self.bot_config)
        except Exception:
            result = None
        if not result:
            return
        qq, nickname = result
        self.bot_config["bot_qq"] = qq
        suffix = "（%s）" % nickname if nickname else ""
        self.logger.info("已自动识别机器人 QQ：%s%s" % (qq, suffix))

    async def connect(self, uri="ws://localhost:3001"):
        """WebSocket 连接主循环"""
        if self._msg_sem is None:
            runtime_cfg = self.bot_config.get("runtime") or {}
            limit = max(1, int(runtime_cfg.get("max_concurrent_messages", 64)))
            self._msg_sem = asyncio.Semaphore(limit)
        waiting_logged = False
        while True:
            try:
                async with websockets.connect(uri) as ws:
                    self.logger.info("已连接至 %s" % uri)
                    waiting_logged = False
                    self._discover_bot_qq()
                    async for message in ws:
                        try:
                            data = json.loads(message)
                            self._spawn_message(data)
                        except json.JSONDecodeError as e:
                            self.plugin_loader.shared_logger.exception(
                                "JSON解析失败 | message_len=%s" % len(str(message)), e
                            )
                        except Exception as e:
                            self.plugin_loader.shared_logger.exception(
                                "消息处理异常 | message_len=%s" % len(str(message)), e
                            )
            except (ConnectionClosed, OSError) as e:
                if not waiting_logged:
                    self.logger.warning(
                        "尚未连接到协议端 %s：%s；请确认 SnowLuma 已启动并在 "
                        "WebUI 扫码登录，程序会自动重试。" % (uri, e))
                    waiting_logged = True
                await asyncio.sleep(5)
            except Exception as e:
                self.logger.exception("连接异常: %s" % e, e)
                await asyncio.sleep(10)


if __name__ == "__main__":
    bot = BotCore()
    bot.setup()
    asyncio.run(bot.connect())
