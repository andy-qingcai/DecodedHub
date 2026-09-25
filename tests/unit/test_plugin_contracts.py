from __future__ import annotations

import importlib
import importlib.util
import pathlib

import pytest

from synth_protocol import synthetic_protocol  # noqa: F401  fixture 导入即生效


def _module(name: str):
    assert importlib.util.find_spec(name) is not None
    return importlib.import_module(name)


def test_all_existing_protocols_load_through_descriptors() -> None:
    plugins = _module("decodehub.decode.plugins")
    # 目录扫描按协议名字典序发现（ADR-026：确定序，跨平台一致）。
    # 协议成员清单派生自目录本身（无中心元组可改，新增协议零测试改动），
    # 此处只守护「加载序 = 字典序」与「加载集 = 发现集」两个来源一致性。
    loaded = plugins.load_plugins()
    assert [item.protocol for item in loaded] == sorted(
        item.protocol for item in loaded)
    assert {item.protocol for item in loaded} == {
        item.protocol for item in plugins.discover_builtin()}
    assert loaded  # 非空：防目录扫描被静默破坏


def test_builtin_plugins_derive_from_directory_not_a_central_list() -> None:
    """ADR-026 核心不变量：内置协议发现 == protocols/ 下带 PLUGIN 的子包目录，
    不存在任何需要随协议增删而修改的中心元组。"""
    plugins = _module("decodehub.decode.plugins")
    import decodehub.decode.protocols as pkg

    folders = {
        p.name for p in pathlib.Path(pkg.__file__).parent.iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
        and (p / "__init__.py").exists()
    }
    discovered = {d.protocol for d in plugins.discover_builtin()}
    assert discovered == folders
    assert set(discovered)  # 非空：防目录扫描被静默破坏


def test_plugin_api_version_mismatch_is_rejected() -> None:
    plugins = _module("decodehub.decode.plugins")
    bad = plugins.PluginDescriptor(
        "bad", "decodehub.decode.protocols.uart", "uart_decode", version="2"
    )
    with pytest.raises(ValueError, match="版本"):
        plugins.load_plugins(extra=[bad])


def test_builtin_plugins_register_complete_runtime_contracts() -> None:
    contracts = _module("decodehub.decode.contracts")
    plugins = _module("decodehub.decode.plugins")
    from decodehub.decode.bindings import all_bindings
    from decodehub.decode.presentation import all_presentations
    from decodehub.decode.registry import get_registry

    bindings = {item.protocol: item for item in all_bindings()}
    presentations = {item.protocol: item for item in all_presentations()}
    for descriptor in plugins.load_plugins():
        binding = bindings[descriptor.protocol]
        assert binding.node_type == descriptor.node_type
        contracts.validate_node_contract(get_registry()[descriptor.node_type])
        contracts.validate_presenter_contract(presentations[descriptor.protocol])


def test_protocol_folder_is_self_describing() -> None:
    """每个协议目录自带全套件（ADR-026）：新增协议零外部改动的结构性保障。
    payload.py 可选（i3c/avsbus 无 payload 提取需求）。"""
    plugins = _module("decodehub.decode.plugins")
    required = ("decode.py", "encode.py", "binding.py", "present.py",
                "events.py", "README.md")
    for descriptor in plugins.load_plugins():
        mod = importlib.import_module(descriptor.module)
        folder = pathlib.Path(mod.__file__).parent
        for piece in required:
            assert (folder / piece).exists(), f"{descriptor.protocol} 缺 {piece}"
        assert getattr(mod, "PLUGIN") is not None


def test_protocol_symbols_reachable_via_legacy_paths() -> None:
    """协议事件类/编码器经惰性转发保持旧导入路径可用（ADR-026 兼容契约）。"""
    from decodehub.decode.events import UartEvent  # noqa: F401  惰性转发
    import decodehub.decode as d

    assert d.UartEvent is UartEvent
    from decodehub.decode.synth import encode_uart  # noqa: F401

    assert callable(encode_uart)


def test_adapter_contract_accepts_adapter_spec() -> None:
    contracts = _module("decodehub.decode.contracts")
    from decodehub.acquisition.adapters import SPECS

    for spec in SPECS.values():
        contracts.validate_adapter_contract(spec)


def test_new_protocol_needs_zero_test_changes(synthetic_protocol) -> None:
    """ADR-026 自证：临时注册一个假协议，本文件的派生断言零改动继续成立。

    假协议走与真实协议相同的注册链（节点/绑定/呈现注册 → 描述符进入
    load_plugins 时过同一套加载期校验；真实协议的描述符来自目录扫描，
    已由 test_builtin_plugins_derive_from_directory_not_a_central_list 守护）。
    此前本文件的协议名字面量清单是四轮协议任务（ethernet/a429/tcpip/smbus）
    适配度报告 §3.1 的同源合并冲突面，现派生化收口。
    """
    plugins = _module("decodehub.decode.plugins")
    import decodehub.decode.protocols as pkg

    synth = synthetic_protocol
    folders = {
        p.name for p in pathlib.Path(pkg.__file__).parent.iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
        and (p / "__init__.py").exists()
    }
    # 磁盘上没有合成协议目录：目录发现不受测试期注册影响
    assert {d.protocol for d in plugins.discover_builtin()} == folders
    # 描述符经完整加载期校验（绑定/呈现/节点/契约）进入插件注册表
    desc = plugins.PluginDescriptor(protocol=synth.protocol, module=__name__,
                                    node_type=synth.node_type)
    loaded = plugins.load_plugins(extra=[desc])
    assert synth.protocol in {d.protocol for d in loaded}
