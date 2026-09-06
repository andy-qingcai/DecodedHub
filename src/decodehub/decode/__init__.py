from .events import DecodeReport, DecodedEvent
from .graph import Edge, Graph, NodeSpec, Param, evaluate, validate
from .registry import NODE_REGISTRY, get_registry, node_catalog, register
from .plugins import PluginDescriptor, load_plugins

# 通用节点静态注册；协议包由 plugins 的目录扫描自动发现（ADR-026，无中心清单）。
from . import nodes as _nodes  # noqa: F401,E402
load_plugins()

# fields 呈现在协议族之后注册（ADR-013 CSV 并集列序契约：新族列追加在尾）
from .fields import register_fields_presentation as _register_fields_presentation
_register_fields_presentation()

__all__ = [
    "DecodeReport", "DecodedEvent",
    "Edge", "Graph", "NodeSpec", "Param", "evaluate", "validate",
    "NODE_REGISTRY", "node_catalog", "register",
    "PluginDescriptor", "load_plugins",
]


def __getattr__(name: str):
    """协议符号惰性导出：协议事件类真身在 protocols/<p>/events.py（ADR-026）。"""
    if name.endswith("Event"):
        from .plugins import resolve_protocol_symbol

        obj = resolve_protocol_symbol(name)
        if obj is not None:
            return obj
    if name == "BUILTIN_PLUGINS":  # 兼容旧导出名：现为目录派生值
        from . import plugins as _plugins

        return _plugins.BUILTIN_PLUGINS
    raise AttributeError(f"decodehub.decode 无属性 {name!r}")
