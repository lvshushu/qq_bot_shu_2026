import os
import asyncio
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional


class LogService:
    """
    日志服务 - 支持滚动备份和级别控制
    """

    # 日志级别映射
    LEVELS = {
        'DEBUG': 0,
        'INFO': 1,
        'WARNING': 2,
        'ERROR': 3
    }

    def __init__(self, config: dict):
        """
        初始化日志服务
        Args:
            config: logging配置字典
        """
        self.config = config
        self.max_lines = config.get('max_lines', 20000)
        self.backup_count = config.get('backup_count', 3)
        self.log_dir = Path(config.get('log_dir', 'data/logs'))
        self.current_level = self.LEVELS.get(config.get('default_level', 'INFO'), 1)

        # 当前插件名（动态设置）
        self.current_plugin = "System"

        # 文件句柄和行数计数
        self.log_file = None
        self.current_lines = 0
        self._lock = threading.RLock()
        self._write_tasks = set()

        # 初始化日志目录和文件
        self._init_log_system()

    def _init_log_system(self):
        """初始化日志系统"""
        # 创建日志目录
        self.log_dir.mkdir(parents=True, exist_ok=True)

        # 主日志文件路径
        self.main_log_path = self.log_dir / "bot.log"

        # 初始化行数统计
        self._count_existing_lines()

        # 如果需要，立即进行滚动检查
        if self.current_lines >= self.max_lines:
            self._rotate_log()

    def _count_existing_lines(self):
        """统计现有日志文件行数"""
        try:
            if self.main_log_path.exists():
                with open(self.main_log_path, 'r', encoding='utf-8') as f:
                    self.current_lines = sum(1 for _ in f)
            else:
                self.current_lines = 0
        except:
            self.current_lines = 0

    def _rotate_log(self):
        """执行日志滚动备份"""
        try:
            # 删除最老的备份文件
            oldest_backup = self.log_dir / f"bot.log.{self.backup_count}"
            if oldest_backup.exists():
                oldest_backup.unlink()

            # 重命名现有的备份文件
            for i in range(self.backup_count - 1, 0, -1):
                old_file = self.log_dir / f"bot.log.{i}"
                new_file = self.log_dir / f"bot.log.{i + 1}"
                if old_file.exists():
                    old_file.rename(new_file)

            # 重命名当前日志文件为备份1
            if self.main_log_path.exists():
                backup_1 = self.log_dir / "bot.log.1"
                self.main_log_path.rename(backup_1)

            # 重置行数计数
            self.current_lines = 0

        except Exception as e:
            print(f"日志滚动失败: {e}")

    def set_plugin_name(self, plugin_name: str):
        """设置当前日志输出的插件名"""
        self.current_plugin = plugin_name

    def _write_log(self, level: str, message: str):
        """
        内部写日志方法
        """
        with self._lock:
            # 检查是否需要滚动
            if self.current_lines >= self.max_lines:
                self._rotate_log()

            # 格式化日志
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log_entry = f"[{timestamp}][{self.current_plugin}][{level}] {message}\n"

            # 写入文件
            try:
                with open(self.main_log_path, 'a', encoding='utf-8') as f:
                    f.write(log_entry)
                self.current_lines += 1
            except Exception as e:
                print(f"写入日志失败: {e}")

    async def _async_write_log(self, level: str, message: str):
        """异步写日志（包装同步方法）"""
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._write_log, level, message)

    def _spawn_write(self, coro):
        """持有异步写日志任务引用，避免被 GC。"""
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()
            return
        self._write_tasks.add(task)
        task.add_done_callback(self._write_tasks.discard)

    def _should_log(self, level: str) -> bool:
        """检查当前级别是否需要记录"""
        level_num = self.LEVELS.get(level, 1)
        return level_num >= self.current_level

    # 公共接口方法
    def debug(self, message: str, async_write: bool = False):
        if self._should_log('DEBUG'):
            if async_write:
                self._spawn_write(self._async_write_log('DEBUG', message))
            else:
                self._write_log('DEBUG', message)

    def info(self, message: str, async_write: bool = False):
        if self._should_log('INFO'):
            if async_write:
                self._spawn_write(self._async_write_log('INFO', message))
            else:
                self._write_log('INFO', message)

    def warning(self, message: str, async_write: bool = False):
        if self._should_log('WARNING'):
            if async_write:
                self._spawn_write(self._async_write_log('WARNING', message))
            else:
                self._write_log('WARNING', message)

    def error(self, message: str, async_write: bool = False):
        if self._should_log('ERROR'):
            if async_write:
                self._spawn_write(self._async_write_log('ERROR', message))
            else:
                self._write_log('ERROR', message)

    def exception(self, message: str, exc: Exception = None, async_write: bool = False):
        """记录异常日志，自动附带完整 traceback"""
        import traceback
        tb = traceback.format_exc() if exc is None else ''.join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        full_msg = f"{message} | Traceback: {tb}"
        self.error(full_msg, async_write)

    def log(self, level: str, message: str, async_write: bool = False):
        """通用日志方法"""
        if level.upper() in self.LEVELS:
            getattr(self, level.lower())(message, async_write)


# 全局日志服务实例（便利店模式）
_global_logger = None


def get_logger(config: Optional[dict] = None) -> LogService:
    """获取全局日志服务实例"""
    global _global_logger
    if _global_logger is None and config:
        _global_logger = LogService(config)
    return _global_logger


def set_global_logger(logger: LogService):
    """设置全局日志服务实例（用于依赖注入）"""
    global _global_logger
    _global_logger = logger