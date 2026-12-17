"""领域错误类型（M1-2）：纯类型，无 IO、无环境、无时钟。

`mihomo_mgr` 直接再导出这几个类（`PoolError = errors.PoolError` 等），
所以 `except PoolError` / `isinstance(...)` / 文案断言在旧入口上完全等价。
"""


class PoolError(Exception):
    pass


class SourceFetchError(PoolError):
    """拉取/转换订阅失败：消息给人读，convert 保留结构化失败原因（可空）。"""

    def __init__(self, message, convert=None):
        super().__init__(str(message))
        self.convert = convert


class ConfigError(PoolError):
    pass


class LocalNodeUnavailable(PoolError):
    """「本机当节点」这条路一个能连上的地址都给不出（没有任何人在听）。"""


class ControllerError(PoolError):
    pass
