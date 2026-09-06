"""协议插件发现——目录即插件，无中心清单（ADR-026）。

内置协议不再登记在任何中心元组里：发现器扫描 ``decodehub.decode.protocols``
下每个子包并读取其 ``PLUGIN`` 描述符，**新增协议 = 新建 ``protocols/<p>/``
自描述目录，其余文件零改动**。外部包仍可通过 ``decodehub.protocols``
entry point 提供模块或 ``PluginDescriptor``；旧的 ``protocols`` 包仍可被
直接导入，兼容既有调用方。
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from importlib import metadata
from types import ModuleType
from typing import Any, Iterable


@dataclass(frozen=True)
class PluginDescriptor:
    protocol: str
    module: str
    node_type: str
    version: str = "1"


PLUGIN_API_VERSION = "1"

_loaded: dict[str, PluginDescriptor] = {}


def discover_builtin() -> tuple[PluginDescriptor, ...]:
    """扫描 protocols/ 子包的 PLUGIN 描述符（按协议名排序，跨平台确定序）。"""
    from . import protocols as _pkg

    out: list[PluginDescriptor] = []
    for mod in pkgutil.iter_modules(_pkg.__path__):
        if not mod.ispkg:
            continue  # _shared 等辅助模块不是插件
        pkg = importlib.import_module(f"{_pkg.__name__}.{mod.name}")
        plugin = getattr(pkg, "PLUGIN", None)
        if not isinstance(plugin, PluginDescriptor):
            raise ValueError(
                f"协议目录 {mod.name!r} 缺少合法 PLUGIN 描述符"
                f"（自描述契约：__init__.py 必须定义 PLUGIN = PluginDescriptor(...)，ADR-026）"
            )
        out.append(plugin)
    out.sort(key=lambda d: d.protocol)
    return tuple(out)


def __getattr__(name: str):
    # 兼容旧导出名：BUILTIN_PLUGINS 由目录派生，不再是手工维护的常量元组
    if name == "BUILTIN_PLUGINS":
        derived = discover_builtin()
        globals()["BUILTIN_PLUGINS"] = derived
        return derived
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _coerce_external_descriptor(ep, obj: Any) -> PluginDescriptor:
    """将 entry point 返回的 module/class/descriptor 归一化。"""
    if isinstance(obj, PluginDescriptor):
        return obj
    if isinstance(obj, dict):
        return PluginDescriptor(**obj)
    candidate = getattr(obj, "PLUGIN", None) or getattr(obj, "PLUGIN_DESCRIPTOR", None)
    if isinstance(candidate, PluginDescriptor):
        return candidate
    if isinstance(candidate, dict):
        return PluginDescriptor(**candidate)
    if isinstance(obj, ModuleType):
        module = obj.__name__
        protocol = getattr(obj, "PROTOCOL", ep.name)
        node_type = getattr(obj, "NODE_TYPE", "")
    elif isinstance(obj, type):
        module = obj.__module__
        protocol = getattr(obj, "PROTOCOL", ep.name)
        node_type = getattr(obj, "NODE_TYPE", "")
    elif isinstance(obj, str):
        module, protocol, node_type = obj, ep.name, ""
    else:
        raise ValueError(f"插件 entry point {ep.name!r} 必须返回 PluginDescriptor/dict/module/class")
    return PluginDescriptor(protocol=protocol, module=module, node_type=node_type)


def _external_descriptors() -> Iterable[PluginDescriptor]:
    try:
        eps = metadata.entry_points()
        selected = eps.select(group="decodehub.protocols") if hasattr(eps, "select") else eps.get("decodehub.protocols", ())
    except Exception:
        return ()
    out: list[PluginDescriptor] = []
    for ep in selected:
        try:
            out.append(_coerce_external_descriptor(ep, ep.load()))
        except TypeError as exc:
            raise ValueError(f"插件 entry point {ep.name!r} descriptor 无效: {exc}") from exc
    return out


def _validate_loaded(desc: PluginDescriptor) -> None:
    from .bindings import all_bindings
    from .presentation import all_presentations
    from .registry import get_registry
    from .contracts import validate_node_contract

    bindings = {b.protocol: b for b in all_bindings()}
    presentations = {p.protocol: p for p in all_presentations()}
    if desc.protocol not in bindings:
        raise ValueError(f"插件 {desc.protocol} 未注册 ProtocolBinding")
    binding = bindings[desc.protocol]
    if desc.node_type and binding.node_type != desc.node_type:
        raise ValueError(f"插件 {desc.protocol} descriptor node_type={desc.node_type!r} 与 binding={binding.node_type!r} 不一致")
    if desc.protocol not in presentations:
        raise ValueError(f"插件 {desc.protocol} 未注册 Presentation")
    node_type = desc.node_type or binding.node_type
    if node_type not in get_registry():
        raise ValueError(f"插件 {desc.protocol} 节点 {node_type!r} 未注册")
    validate_node_contract(get_registry()[node_type])


def load_plugins(extra: Iterable[PluginDescriptor] | None = None) -> tuple[PluginDescriptor, ...]:
    """加载并校验内置（目录发现）/外部协议，重复调用幂等。"""
    descriptors = discover_builtin() + tuple(extra or ()) + tuple(_external_descriptors())
    seen: set[str] = set()
    for desc in descriptors:
        if desc.protocol in seen:
            raise ValueError(f"协议插件重复发现: {desc.protocol}")
        seen.add(desc.protocol)
        if desc.version != PLUGIN_API_VERSION:
            raise ValueError(
                f"插件 {desc.protocol} descriptor 版本 {desc.version!r} 不兼容；"
                f"当前 API 版本 {PLUGIN_API_VERSION!r}"
            )
        if desc.protocol in _loaded:
            continue
        importlib.import_module(desc.module)
        _validate_loaded(desc)
        _loaded[desc.protocol] = desc
    return tuple(_loaded[p.protocol] for p in descriptors if p.protocol in _loaded)


def resolve_protocol_symbol(name: str) -> Any | None:
    """按名在各协议包上解析符号（协议事件类等惰性兼容导出的唯一实现）。"""
    for desc in load_plugins():
        mod = importlib.import_module(desc.module)
        obj = getattr(mod, name, None)
        if obj is not None:
            return obj
    return None
