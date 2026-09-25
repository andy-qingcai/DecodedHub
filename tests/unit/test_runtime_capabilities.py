from __future__ import annotations

import importlib
import importlib.util

from synth_protocol import synthetic_protocol  # noqa: F401  fixture 导入即生效


def _capabilities():
    assert importlib.util.find_spec("decodehub.decode.capabilities") is not None
    return importlib.import_module("decodehub.decode.capabilities")


def _assert_matrix_consistent(extra=None):
    """能力矩阵与各注册表互证（ADR-026：无中心清单可改，成员只增不改测试）。

    四来源交叉一致：插件注册表 == 绑定注册表 == 呈现注册表（除通用 fields 族）
    == 能力矩阵；`extra` 供自证测试注入合成协议描述符（真实协议的描述符来自
    目录扫描，见 test_plugin_contracts）。
    """
    capabilities = _capabilities()
    from decodehub.acquisition.adapters import SUPPORTED_FORMATS
    from decodehub.decode.bindings import all_bindings
    from decodehub.decode.presentation import all_presentations
    from decodehub.decode.plugins import load_plugins

    matrix = capabilities.capability_matrix()
    protocols = {item["protocol"] for item in matrix["protocols"]}
    assert protocols == {d.protocol for d in load_plugins(extra)}
    assert protocols == {b.protocol for b in all_bindings()}
    assert protocols == {p.protocol for p in all_presentations()} - {"fields"}
    assert set(matrix["formats"]) == set(SUPPORTED_FORMATS)
    # 结构不变量：每协议必有节点与呈现、schema 版本统一
    assert all(item["node_type"] and item["presentation"] for item in matrix["protocols"])
    assert all(item["schema_version"] == "1.0" for item in matrix["protocols"])
    return matrix


def test_runtime_matrix_matches_live_registries() -> None:
    _assert_matrix_consistent()


def test_runtime_formats_include_adapter_options() -> None:
    matrix = _capabilities().capability_matrix()
    assert matrix["formats"]["kingst_bin"]["options"]["sample_rate"]["required"] is True
    assert matrix["formats"]["sigrok_sr"]["options"] == {}


def test_mcp_lock_protocol_enum_is_runtime_derived() -> None:
    capabilities = _capabilities()
    from decodehub.mcp_server.tools import TOOLS

    lock = next(tool for tool in TOOLS if tool.name == "lock_protocol")
    assert lock.schema["properties"]["protocol"]["enum"] == [
        item["protocol"] for item in capabilities.protocol_capabilities()
    ]


def test_new_protocol_needs_zero_test_changes(synthetic_protocol) -> None:
    """ADR-026 自证：临时注册一个假协议，能力矩阵自动一致接纳（零测试改动）。

    此前本文件的能力矩阵协议集合是字面量清单（ethernet/a429/tcpip/smbus 四轮
    适配度报告 §3.1 的同源合并冲突面），现派生化收口。
    """
    capabilities = _capabilities()
    from decodehub.decode.plugins import PluginDescriptor

    synth = synthetic_protocol
    matrix = _assert_matrix_consistent(extra=[PluginDescriptor(
        protocol=synth.protocol, module=__name__, node_type=synth.node_type)])
    entry = next(item for item in matrix["protocols"]
                 if item["protocol"] == synth.protocol)
    assert entry["presentation"] == synth.protocol
    assert entry["upstream"] is None
    assert "prefix" in entry["params"]  # 节点 PARAMS doc 派生进目录
