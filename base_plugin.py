from services.base_service import BaseService
from services.log_service import LogService

class BasePlugin:
    """
    插件基类
    所有插件必须继承此类并实现必要属性和方法
    """

    # 插件支持的键值对映射
    # 格式: {"message_type": ["group", "private"], "notice_type": ["group_increase"]}
    # 或简化版: ["message_type:group", "notice_type:group_increase"]
    supported_keys = {}

    # 插件优先级（数字越小优先级越高，默认100）
    priority = 100

    # 插件名称（用于日志和识别）
    plugin_name = "未命名插件"

    def __init__(self,logger=None,base_service=None):
        """
        初始化插件
        Args:
            logger: 日志服务实例，由插件加载器注入
            b_s:基础服务,包括收发消息
        """
        self.b_s = base_service

        self.logger =logger

    async def process(self, data: dict) -> bool:
        """
        处理消息的核心方法
        Args:
            data: 原始消息数据字典
        Returns:
            bool: 处理成功返回True，否则False
        """
        raise NotImplementedError("子类必须实现process方法")
