import importlib
import inspect
import pkgutil
import os
import sys
from pathlib import Path
from typing import Dict, Type, List, Tuple
from base_plugin import BasePlugin
from services.base_service import BaseService


class PluginLoader:
    """
    插件动态加载器
    """

    def __init__(self, modules_dir: str = "modules",logger=None,base_service: BaseService = None):
        self.modules_dir = modules_dir
        self.shared_logger = logger  # 接收共享的Logger
        self.shared_base_service = base_service  # 接收共享的BaseService
        # 插件映射表：{匹配键: (插件类, 优先级)}；保留为“第一个”兼容视图
        self.plugin_map: Dict[str, Tuple[Type[BasePlugin], int]] = {}
        # 1:N 路由表：{匹配键: [(插件类, 优先级), ...]}
        self.plugin_map_multi: Dict[str, List[Tuple[Type[BasePlugin], int]]] = {}
        # 插件实例缓存（可选）
        self.plugin_instances: Dict[str, BasePlugin] = {}
        # 所有加载的插件类
        self.loaded_plugins: List[Type[BasePlugin]] = []

    def _log(self, message, level="info"):
        if self.shared_logger:
            writer = getattr(self.shared_logger, level, None)
            if writer:
                writer(message)
                return
        print(message)

    def _discover_modules(self) -> List[str]:
        """发现modules目录下所有Python模块"""
        modules = []
        base_path = Path(self.modules_dir)

        if not base_path.exists():
            self._log(f"警告: 插件目录 {self.modules_dir} 不存在")
            return modules

        for root, _, files in os.walk(base_path):
            # 转换为模块路径（例如: modules.group.group_message）
            rel_path = Path(root).relative_to(base_path) if root != str(base_path) else Path("")

            for file in files:
                if file.endswith('.py') and file != '__init__.py':
                    # 构建模块导入路径
                    module_parts = []
                    if rel_path.parts:
                        module_parts.extend(rel_path.parts)
                    module_parts.append(file[:-3])  # 去掉.py

                    modules.append(".".join(module_parts))

        return modules

    def _import_module(self, module_name: str):
        """动态导入模块"""
        full_module_name = f"{self.modules_dir}.{module_name}"
        try:
            module = importlib.import_module(full_module_name)
            return module
        except ImportError as e:
            self._log(f"导入模块失败 {full_module_name}: {e}")
            return None

    def _register_plugin(self, plugin_class: Type[BasePlugin]):
        """注册单个插件类"""
        if not issubclass(plugin_class, BasePlugin):
            return

        if plugin_class is BasePlugin:
            return

        plugin_name = getattr(plugin_class, 'plugin_name', plugin_class.__name__)

        # 处理supported_keys的两种格式
        supported_keys = getattr(plugin_class, 'supported_keys', {})
        priority = getattr(plugin_class, 'priority', 100)

        registered = False

        if isinstance(supported_keys, dict):
            # 格式1: {"key": ["value1", "value2"]}
            for key, values in supported_keys.items():
                if isinstance(values, list):
                    for value in values:
                        match_key = f"{key}:{value}"
                        self._add_to_map(match_key, plugin_class, priority, plugin_name)
                        registered = True
        elif isinstance(supported_keys, list):
            # 格式2: ["key:value", "key2:value2"]
            for key_value in supported_keys:
                if ':' in key_value:
                    self._add_to_map(key_value, plugin_class, priority, plugin_name)
                    registered = True

        if registered:
            self.loaded_plugins.append(plugin_class)
            self._log(f"已注册插件: {plugin_name}")
        else:
            self._log(f"警告: 插件 {plugin_name} 没有定义有效的supported_keys")

    def _add_to_map(self, match_key: str, plugin_class: Type[BasePlugin],
                    priority: int, plugin_name: str):
        """添加插件到映射表；plugin_map 保留第一个，multi 保存全部。"""
        self.plugin_map_multi.setdefault(match_key, []).append(
            (plugin_class, priority))
        if match_key in self.plugin_map:
            existing_plugin, existing_priority = self.plugin_map[match_key]
            if priority < existing_priority:
                # 新插件优先级更高，替换
                self.plugin_map[match_key] = (plugin_class, priority)
                self._log(f"  覆盖: {match_key} -> {plugin_name} (优先级: {priority})")
            elif priority == existing_priority:
                # 相同优先级，后加载的覆盖
                self.plugin_map[match_key] = (plugin_class, priority)
                self._log(f"  覆盖: {match_key} -> {plugin_name}")
            else:
                self._log(f"  跳过: {match_key} (已有更高优先级插件)")
        else:
            self.plugin_map[match_key] = (plugin_class, priority)
            self._log(f"  注册: {match_key} -> {plugin_name}")

    # 在PluginLoader内部创建插件实例时
    def create_instance(self, plugin_class):
        # 创建实例时传入共享服务
        instance = plugin_class(
            logger=self.shared_logger,
            base_service=self.shared_base_service
        )
        return instance

    def get_instance(self, plugin_class):
        """复用插件实例，避免每条消息重复初始化"""
        key = plugin_class.__name__
        if key not in self.plugin_instances:
            self.plugin_instances[key] = self.create_instance(plugin_class)
        return self.plugin_instances[key]
    def load_all(self):
        """加载所有插件"""
        self._log("开始扫描插件...")

        # 确保modules目录在Python路径中
        if self.modules_dir not in sys.path:
            sys.path.insert(0, self.modules_dir)

        # 添加__init__.py使modules成为包
        init_file = Path(self.modules_dir) / "__init__.py"
        if not init_file.exists():
            init_file.touch()

        modules = self._discover_modules()

        if not modules:
            self._log("未找到任何插件模块")
            return

        self._log(f"发现 {len(modules)} 个模块")

        for module_name in modules:
            module = self._import_module(module_name)
            if module:
                # 查找模块中的所有BasePlugin子类
                for name, obj in inspect.getmembers(module, inspect.isclass):
                    if (issubclass(obj, BasePlugin) and
                            obj is not BasePlugin and
                            obj.__module__ == module.__name__):
                        self._register_plugin(obj)

        self._log(f"插件加载完成，共 {len(self.loaded_plugins)} 个插件类")
        self._log(f"注册了 {len(self.plugin_map)} 个消息处理器")

    def get_plugin(self, key: str, value: str) -> Type[BasePlugin] | None:
        """根据键值获取第一个插件类（兼容旧调用）。"""
        match_key = f"{key}:{value}"
        if match_key in self.plugin_map:
            return self.plugin_map[match_key][0]
        return None

    def get_plugins(self, key: str, value: str) -> List[Type[BasePlugin]]:
        """按优先级返回该键值下的全部插件类（1:N 路由）。"""
        items = self.plugin_map_multi.get(f"{key}:{value}", [])
        return [plugin for plugin, _ in sorted(items, key=lambda x: x[1])]

    def get_all_handlers(self, data: dict) -> List[Type[BasePlugin]]:
        """获取所有能处理此消息的插件类（按优先级排序、去重）。"""
        handlers = []

        for key in data:
            if isinstance(data[key], (str, int, float, bool)):
                match_key = f"{key}:{data[key]}"
                handlers.extend(self.plugin_map_multi.get(match_key, []))

        handlers.sort(key=lambda x: x[1])
        result = []
        seen = set()
        for plugin_class, _ in handlers:
            if plugin_class in seen:
                continue
            seen.add(plugin_class)
            result.append(plugin_class)
        return result

    def reload(self):
        """重新加载所有插件（热重载）"""
        self._log("重新加载插件...")
        self.plugin_map.clear()
        self.plugin_map_multi.clear()
        self.loaded_plugins.clear()

        # 清理模块缓存
        for module_name in list(sys.modules.keys()):
            if module_name.startswith(f"{self.modules_dir}."):
                del sys.modules[module_name]

        self.load_all()


# 单例模式（可选）
_global_loader = None


def get_plugin_loader() -> PluginLoader:
    """获取全局插件加载器实例"""
    global _global_loader
    if _global_loader is None:
        _global_loader = PluginLoader()
    return _global_loader