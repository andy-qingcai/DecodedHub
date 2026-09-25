"""分层解码链（ADR-027）：upstream 绑定 / chained 建图 / 锁定编排 / 新鲜度 / 序列化。

通用性硬要求的落实处：本文件**不建任何协议目录**——两个（测试中临时注册的）
合成协议 syntha/synthb 直接 register 节点 + register_binding，证明任意
events→events 协议都能链上（uart → syntha → synthb 三级链）。fixture 在
teardown 时把合成协议从全部注册表彻底清除，不污染其他测试的全局断言。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from decodehub.app import services
from decodehub.app.profile import validate_profile_dict
from decodehub.app.session import SessionState
from decodehub.decode.bindings import (
    UP_PREFIX,
    ProtocolBinding,
    get_binding,
    graph_fingerprint,
    register_binding,
)
from decodehub.decode.events import DecodedEvent
from decodehub.decode.graph import Graph, GraphValidationError, Param, validate
from decodehub.decode.registry import NODE_REGISTRY, get_registry, register
from decodehub.decode.synth import analogify, encode_uart, save_kingst_csv
from decodehub.shared.errors import ConfigError, ProtocolLockError

# ------------------------------------------------------------ 合成协议设施 ---


class _SynthRegistry:
    """测试内临时注册合成 events→events 协议；cleanup() 全量回滚注册表。"""

    def __init__(self) -> None:
        self._nodes: list[str] = []
        self._bindings: list[str] = []
        self._kinds: list[str] = []

    def register(self, protocol: str, upstream: str | None) -> None:
        from decodehub.decode import schema
        from decodehub.decode.bindings import _BINDINGS

        node_type = f"{protocol}_decode"

        def run(_self, inputs, params):
            out = []
            for ev in inputs["in"]:
                if ev.kind.split(".")[0] != upstream:
                    continue  # 链式节点只消费匹配自己的上游事件，其余丢弃
                out.append(DecodedEvent(kind=f"{protocol}.item", t_start=ev.t_start,
                                        t_end=ev.t_end,
                                        label=f"{params['prefix']}{protocol}:{ev.label}"))
            return {"out": out}

        cls = type(node_type, (), {
            "TYPE": node_type,
            "INPUTS": {"in": "events"},
            "OUTPUTS": {"out": "events"},
            "PARAMS": {"prefix": Param("str", default="", doc="标签前缀（测试用）")},
            "run": run,
        })
        register(cls)
        self._nodes.append(node_type)
        register_binding(ProtocolBinding(
            protocol=protocol, node_type=node_type, roles=(),
            hint=f"合成协议 {protocol}（测试用，消费 {upstream} 事件）",
            upstream=upstream,
        ))
        self._bindings.append(protocol)
        kind = f"{protocol}.item"
        schema.register_kinds([kind])
        self._kinds.append(kind)
        assert protocol in _BINDINGS  # 注册成功自检（失败立即暴露而非静默）

    def cleanup(self) -> None:
        from decodehub.decode import schema
        from decodehub.decode.bindings import _BINDINGS

        for p in self._bindings:
            _BINDINGS.pop(p, None)
        for n in self._nodes:
            NODE_REGISTRY.pop(n, None)
        for k in self._kinds:
            schema._KNOWN_KINDS.discard(k)
        self._nodes.clear()
        self._bindings.clear()
        self._kinds.clear()


@pytest.fixture()
def synth():
    reg = _SynthRegistry()
    reg.register("syntha", upstream="uart")
    reg.register("synthb", upstream="syntha")
    yield reg
    reg.cleanup()


@pytest.fixture()
def chain_state(tmp_path):
    """单源会话（别名 cap1）+ 该源的采集文件路径。"""
    p = tmp_path / "cap1.csv"
    save_kingst_csv(encode_uart(b"CHAIN", baud=115200, idle_bits=2.0, seed=1), p)
    st = SessionState()
    services.ingest(st, str(p), None, None)
    return st, p


def _analog_chain_state():
    """单模拟源会话（别名 cap1）：链式锁在模拟源上的白名单行为用。"""
    from decodehub.acquisition.project import Project, SourceEntry
    from decodehub.shared.waves import Capture, CaptureMeta

    ch = analogify(encode_uart(b"CHAIN", baud=115200, idle_bits=2.0, seed=1),
                   name="TX", fs=10_000_000.0)
    st = SessionState()
    st.project = Project()
    st.project.add(SourceEntry(alias="cap1", capture=Capture(
        meta=CaptureMeta(source_kind="synth", format_key="synth"),
        analog=[ch], capture_id="synth-analog")))
    return st


# ---------------------------------------------------------------- 引擎层 ---


class TestChainedGraphShape:
    def test_graph_kind_and_build_shape(self, synth):
        from decodehub.decode.bindings import build_lock_graph

        up = Graph()
        up.add_node("pick", "digital_pick")
        up.add_node("uart_decode", "uart_decode", rx="TX")
        up.add_edge("pick", "out", "uart_decode", "in")

        b = get_binding("syntha")
        assert b.graph_kind_for(SimpleNamespace(digital=object())) == "chained"
        assert b.graph_kind_for(SimpleNamespace(digital=None)) == "chained"

        graph, input_nodes = build_lock_graph(b, channel_map={}, tool_params={},
                                              source_kind="digital", upstream_graph=up)
        validate(graph, get_registry())
        assert set(graph.nodes) == {"up_pick", "up_uart_decode", "syntha_decode"}
        assert graph.incoming("syntha_decode")["in"] == (f"{UP_PREFIX}uart_decode", "out")
        assert input_nodes["upstream"] == f"{UP_PREFIX}pick"
        # 克隆保真：上游子图参数原样内嵌
        assert graph.nodes[f"{UP_PREFIX}uart_decode"].params == {"rx": "TX"}

    def test_multi_root_upstream_clone(self, synth):
        """上游图多根（如扇入锁）且汇唯一时整图克隆仍成立——注入映射由应用层继承。"""
        from decodehub.decode.bindings import build_lock_graph

        up = Graph()
        up.add_node("p1", "digital_pick")
        up.add_node("uart_decode", "uart_decode", rx="TX")
        up.add_edge("p1", "out", "uart_decode", "in")
        up.add_node("p2", "analog_pick")
        up.add_node("downlink_decode", "downlink_decode")
        up.add_edge("uart_decode", "out", "downlink_decode", "sync")
        up.add_edge("p2", "out", "downlink_decode", "in")  # 两根（p1/p2）、一汇
        graph, _nodes = build_lock_graph(get_binding("syntha"), channel_map={},
                                         tool_params={}, source_kind="digital",
                                         upstream_graph=up)
        validate(graph, get_registry())
        assert {"up_p1", "up_p2", "up_uart_decode", "up_downlink_decode",
                "syntha_decode"} == set(graph.nodes)

    def test_type_mismatch_upstream_sink_rejected(self, synth):
        """上游汇输出非 events（严格端口类型）→ type-match 校验错误，无隐式转换。"""
        from decodehub.decode.bindings import build_lock_graph

        up = Graph()
        up.add_node("pick", "digital_pick")  # 汇输出 digital 而非 events
        graph, _ = build_lock_graph(get_binding("syntha"), channel_map={},
                                    tool_params={}, source_kind="digital",
                                    upstream_graph=up)
        with pytest.raises(GraphValidationError, match="type-match"):
            validate(graph, get_registry())

    def test_anchor_and_upstream_mutually_exclusive(self, synth):
        from decodehub.decode.bindings import build_lock_graph

        with pytest.raises(ValueError, match="互斥"):
            build_lock_graph(get_binding("syntha"), channel_map={}, tool_params={},
                             source_kind="digital", anchor_graph=Graph(),
                             upstream_graph=Graph())

    def test_graph_fingerprint_sensitive_to_params(self, synth):
        def make(rx: str) -> Graph:
            g = Graph()
            g.add_node("pick", "digital_pick")
            g.add_node("uart_decode", "uart_decode", rx=rx)
            g.add_edge("pick", "out", "uart_decode", "in")
            return g

        assert graph_fingerprint(make("TX")) == graph_fingerprint(make("TX"))
        assert graph_fingerprint(make("TX")) != graph_fingerprint(make("RX"))


class TestBindingRegistration:
    def test_rejects_upstream_plus_requires_sync(self, synth):
        with pytest.raises(ValueError, match="requires_sync"):
            register_binding(ProtocolBinding(
                protocol="synthx", node_type="syntha_decode", roles=(),
                upstream="uart", requires_sync="uart"))

    def test_rejects_upstream_plus_analog_direct(self, synth):
        with pytest.raises(ValueError, match="analog_direct"):
            register_binding(ProtocolBinding(
                protocol="synthx", node_type="syntha_decode", roles=(),
                upstream="uart", analog_direct=True))

    def test_rejects_upstream_with_roles(self, synth):
        with pytest.raises(ValueError, match="纯事件消费者"):
            register_binding(ProtocolBinding(
                protocol="synthx", node_type="syntha_decode", roles=("rx",),
                needs={"min_digital": 1}, upstream="uart"))

    def test_capabilities_present_upstream(self, synth):
        from decodehub.decode.capabilities import protocol_catalog

        cat = protocol_catalog()
        assert cat["syntha"]["upstream"] == "uart"
        assert cat["synthb"]["upstream"] == "syntha"
        assert cat["uart"]["upstream"] is None
        assert "uart_source" in cat["syntha"]["params"]

    def test_chained_catalog_excludes_slicer_params(self, synth):
        """能力目录不向链式协议泄漏 slicer 参数（目录承诺 = lock 行为，ADR-027）。

        链式协议永不建 slicer 节点（build_lock_graph 的 upstream 分支早于切片
        分支）：目录展示 threshold/hysteresis/names 就是承诺 lock 永不接受的参数。
        """
        from decodehub.decode.capabilities import protocol_catalog

        cat = protocol_catalog()
        slicer_keys = {"threshold", "hysteresis", "names"}
        assert not slicer_keys & set(cat["syntha"]["params"])
        assert not slicer_keys & set(cat["synthb"]["params"])
        assert set(cat["syntha"]["params"]) == {"prefix", "uart_source"}
        assert slicer_keys <= set(cat["uart"]["params"])  # 数字协议仍声明切片参数


# ------------------------------------------------------------ 锁定编排 ---


class TestChainLockOrchestration:
    def test_three_level_chain_lock_and_decode(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {"baud": 115200}, None)
        services.lock_protocol(st, "syntha", {}, None)
        services.lock_protocol(st, "synthb", {}, None)
        services.run_decode(st, None, None)
        assert set(st.reports) == {"cap1|uart", "cap1|syntha", "cap1|synthb"}
        a = [e.label for e in st.reports["cap1|syntha"].events if e.kind == "syntha.item"]
        b = [e.label for e in st.reports["cap1|synthb"].events if e.kind == "synthb.item"]
        assert a, "上游 uart 应解出帧事件"
        assert b == [f"synthb:{x}" for x in a]  # 事件逐级流经两个合成协议
        lk = st.locks["cap1|syntha"]
        assert lk.graph_kind == "chained"
        assert lk.upstream_key == "cap1|uart"
        assert lk.upstream_fp == graph_fingerprint(st.locks["cap1|uart"].graph)
        # 注入映射继承自上游锁（同源）
        assert lk.source_inputs == {f"{UP_PREFIX}{nid}": a_
                                    for nid, a_ in st.locks["cap1|uart"].source_inputs.items()}

    def test_chain_requires_upstream_locked(self, synth, chain_state):
        st, _p = chain_state
        with pytest.raises(ProtocolLockError, match="上游尚未"):
            services.lock_protocol(st, "syntha", {}, None)

    def test_chain_requires_same_source_upstream(self, synth, chain_state, tmp_path):
        st, p1 = chain_state
        p2 = tmp_path / "cap2.csv"
        save_kingst_csv(encode_uart(b"OTHER", baud=115200, idle_bits=2.0, seed=2), p2)
        services.add_source(st, str(p2), None, None)
        services.lock_protocol(st, "uart", {"baud": 115200}, "cap1")
        with pytest.raises(ProtocolLockError, match="同源"):
            services.lock_protocol(st, "syntha", {}, "cap2")

    def test_upstream_param_disambiguation(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {"baud": 115200}, None, name="uart1")
        services.lock_protocol(st, "uart", {"baud": 9600}, None, name="uart2")
        with pytest.raises(ProtocolLockError, match="uart_source"):
            services.lock_protocol(st, "syntha", {}, None)
        services.lock_protocol(st, "syntha", {"uart_source": "cap1|uart1"}, None)
        # 消歧参数物化进 params（重建/档案序列化复用）
        assert st.locks["cap1|syntha"].params["uart_source"] == "cap1|uart1"

    def test_unknown_param_rejected_on_chain_lock(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {}, None)
        with pytest.raises(ProtocolLockError, match="未知参数"):
            services.lock_protocol(st, "syntha", {"prefx": "x"}, None)

    def test_chained_lock_on_analog_source_rejects_slicer_params(self, synth):
        """模拟源上的链式锁不路由 slicer 参数（与能力目录同一并入规则）。

        修复前模拟源上 slicer 参数被静默接受，参数随锁持久化却无节点可路由
        （死配置）；数字协议自身（uart）在同源上仍可配切片参数。
        """
        st = _analog_chain_state()
        services.lock_protocol(st, "uart", {"threshold": 1.2}, None)
        with pytest.raises(ProtocolLockError, match="未知参数"):
            services.lock_protocol(st, "syntha", {"threshold": 1.2}, None)
        services.lock_protocol(st, "syntha", {}, None)
        graph = st.locks["cap1|syntha"].graph
        # 克隆的上游子图（含 uart 的切片节点）+ 本协议解码节点，无新增自有切片
        assert set(graph.nodes) == {"up_apick", "up_slice", "up_uart_decode",
                                    "syntha_decode"}

    def test_mutual_upstream_cycle_fails_clear(self, synth, chain_state):
        """互相声明 upstream 的两个协议谁都不能先锁——报错清晰而非死锁/成图。"""
        st, _p = chain_state
        synth.register("synthc", upstream="synthd")
        synth.register("synthd", upstream="synthc")
        with pytest.raises(ProtocolLockError, match="上游尚未"):
            services.lock_protocol(st, "synthc", {}, None)
        with pytest.raises(ProtocolLockError, match="上游尚未"):
            services.lock_protocol(st, "synthd", {}, None)

    def test_chained_lock_as_pipeline_tap_source(self, synth, chain_state):
        """链式锁的报告可再被管线 tap（与普通锁同一 sink 语义）。"""
        st, _p = chain_state
        services.lock_protocol(st, "uart", {}, None)
        services.lock_protocol(st, "syntha", {}, None)
        services.bind_pipeline(st, "items", "cap1|syntha",
                               [{"type": "event_filter", "kinds": ["syntha.item"]}])
        services.run_decode(st, None, None)
        assert "cap1|items" in st.reports


# ---------------------------------------------------------------- 新鲜度 ---


class TestFreshness:
    def test_relock_upstream_refreshes_chain(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {"baud": 115200, "data_bits": 8}, None)
        services.lock_protocol(st, "syntha", {}, None)
        services.lock_protocol(st, "synthb", {}, None)
        services.run_decode(st, None, None)
        old_fp_a = st.locks["cap1|syntha"].upstream_fp
        old_fp_b = st.locks["cap1|synthb"].upstream_fp
        assert st.locks["cap1|syntha"].graph.nodes[f"{UP_PREFIX}uart_decode"] \
            .params["data_bits"] == 8

        # 上游缺失 → 显式报错（不静默用过期子图）
        services.unlock_protocol(st, None, "uart")
        with pytest.raises(ProtocolLockError, match="已不存在"):
            services.run_decode(st, None, None)

        # 重锁上游（换参数）→ 链式下游自动重克隆，事件继续产出
        services.lock_protocol(st, "uart", {"baud": 115200, "data_bits": 7}, None)
        services.run_decode(st, None, None)
        lk_a = st.locks["cap1|syntha"]
        lk_b = st.locks["cap1|synthb"]
        assert lk_a.graph.nodes[f"{UP_PREFIX}uart_decode"].params["data_bits"] == 7
        assert lk_a.upstream_fp == graph_fingerprint(st.locks["cap1|uart"].graph)
        assert lk_a.upstream_fp != old_fp_a
        # 多级链传递：syntha 的图已变 → synthb 也重建并指向新图
        assert lk_b.upstream_fp == graph_fingerprint(lk_a.graph)
        assert lk_b.upstream_fp != old_fp_b
        assert lk_b.graph.nodes[f"{UP_PREFIX}syntha_decode"].type == "syntha_decode"
        assert {k for k in st.reports} == {"cap1|uart", "cap1|syntha", "cap1|synthb"}

    def test_no_rebuild_when_upstream_fingerprint_unchanged(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {}, None)
        services.lock_protocol(st, "syntha", {}, None)
        graph_before = st.locks["cap1|syntha"].graph
        services.run_decode(st, None, None)
        assert st.locks["cap1|syntha"].graph is graph_before  # 未重建（同一图对象）

    def test_overrides_on_chained_lock_relocks(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {}, None)
        services.lock_protocol(st, "syntha", {"prefix": "P"}, None)
        services.run_decode(st, {"prefix": "Q"}, "cap1|syntha")
        report = st.reports["cap1|syntha"]
        assert report.events
        assert all(e.label.startswith("Q") for e in report.events)
        assert "cap1|syntha" in st.locks  # 重建即替换，锁仍在
        assert st.locks["cap1|syntha"].params["prefix"] == "Q"

    def test_unlock_message_mentions_chain_dependents(self, synth, chain_state):
        st, _p = chain_state
        services.lock_protocol(st, "uart", {}, None)
        services.lock_protocol(st, "syntha", {}, None)
        msg = services.unlock_protocol(st, None, "uart")
        assert "链式锁" in msg and "cap1|syntha" in msg


# ---------------------------------------------------------------- 序列化 ---


class TestSerialization:
    def test_profile_roundtrip_chain(self, synth, chain_state, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        st, p1 = chain_state
        services.lock_protocol(st, "uart", {"baud": 115200}, None)
        services.lock_protocol(st, "syntha", {}, None)
        services.save_profile(st, "chain-proj", "")
        data = json.loads(
            (tmp_path / "profiles" / "chain-proj.json").read_text(encoding="utf-8"))
        syntha_lock = next(l for l in data["locks"] if l["protocol"] == "syntha")
        assert syntha_lock["params"]["uart_source"] == "cap1|uart"

        st2 = SessionState()
        services.open_project(st2, "chain-proj", {"cap1": str(p1)})
        services.run_decode(st2, None, None)
        assert st2.reports["cap1|syntha"].events
        assert st2.locks["cap1|syntha"].upstream_key == "cap1|uart"

    def test_profile_validation_chain_order(self, synth):
        base = {"name": "p", "version": 1,
                "sources": [{"alias": "cap1", "format": None, "options": {}}]}
        data = {**base, "locks": [
            {"source": "cap1", "protocol": "uart", "params": {}},
            {"source": "cap1", "protocol": "syntha", "params": {"uart_source": "cap1|uart"}},
        ]}
        assert not [p for p in validate_profile_dict(data) if "链" in p]

        reversed_locks = {**base, "locks": list(reversed(data["locks"]))}
        problems = validate_profile_dict(reversed_locks)
        assert any("链序错误" in p for p in problems)

        missing = {**base, "locks": [
            {"source": "cap1", "protocol": "syntha", "params": {}}]}
        problems = validate_profile_dict(missing)
        assert any("上游未定位" in p for p in problems)

        ambiguous = {**base, "locks": [
            {"source": "cap1", "protocol": "uart", "name": "uart1", "params": {}},
            {"source": "cap1", "protocol": "uart", "name": "uart2", "params": {}},
            {"source": "cap1", "protocol": "syntha", "params": {}}]}
        problems = validate_profile_dict(ambiguous)
        assert any("uart_source" in p for p in problems)

    def test_config_inline_chain_order(self, synth, tmp_path):
        def toml_of(locks: str) -> str:
            return f"""
version = 1
[runs.main]
[runs.main.decode.sources.cap1]
format = "kingst_csv"
{locks}
[runs.main.captures]
cap1 = "x.csv"
"""

        good = toml_of("""
[[runs.main.decode.locks]]
source = "cap1"
protocol = "uart"
[[runs.main.decode.locks]]
source = "cap1"
protocol = "syntha"
""")
        (tmp_path / "good.toml").write_text(good, encoding="utf-8")
        from decodehub.app.config import load_config

        cfg = load_config(tmp_path / "good.toml")
        assert [lk.protocol for lk in cfg.runs["main"].inline_spec.locks] == \
            ["uart", "syntha"]

        bad = toml_of("""
[[runs.main.decode.locks]]
source = "cap1"
protocol = "syntha"
[[runs.main.decode.locks]]
source = "cap1"
protocol = "uart"
""")
        (tmp_path / "bad.toml").write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError, match="链序错误"):
            load_config(tmp_path / "bad.toml")

    def test_cli_validate_reports_chain_order(self, synth, chain_state, tmp_path,
                                              monkeypatch):
        monkeypatch.chdir(tmp_path)
        from decodehub.cli.main import main

        st, p1 = chain_state
        good = f"""
version = 1
[runs.main]
[runs.main.decode.sources.cap1]
format = "kingst_csv"
[[runs.main.decode.locks]]
source = "cap1"
protocol = "uart"
[[runs.main.decode.locks]]
source = "cap1"
protocol = "syntha"
[runs.main.captures]
cap1 = "{p1}"
"""
        (tmp_path / "decodehub.toml").write_text(good, encoding="utf-8")
        assert main(["validate", str(tmp_path / "decodehub.toml")]) == 0

        bad = good.replace(
            'protocol = "uart"\n[[runs.main.decode.locks]]\nsource = "cap1"\n'
            'protocol = "syntha"',
            'protocol = "syntha"\n[[runs.main.decode.locks]]\nsource = "cap1"\n'
            'protocol = "uart"')
        (tmp_path / "decodehub.toml").write_text(bad, encoding="utf-8")
        assert main(["validate", str(tmp_path / "decodehub.toml")]) == 1


# ------------------------------------------------------- 呈现 / 导出 / 增量 ---


class TestRenderExportIncremental:
    def test_render_export_multifamily_same_source(self, synth, chain_state,
                                                   tmp_path, monkeypatch):
        monkeypatch.setenv("MPLBACKEND", "Agg")
        st, _p = chain_state
        services.lock_protocol(st, "uart", {"baud": 115200}, None)
        services.lock_protocol(st, "syntha", {}, None)
        services.lock_protocol(st, "synthb", {}, None)
        services.run_decode(st, None, None)

        # 同一源多族事件（uart.* + syntha.* + synthb.*）逐报告导出全部可用
        p_csv = services.export_events(st, "csv", str(tmp_path / "a.csv"),
                                       None, protocol="syntha")
        p_json = services.export_events(st, "json", str(tmp_path / "b.json"),
                                        None, protocol="syntha")
        p_md = services.export_events(st, "md", str(tmp_path / "u.md"),
                                      None, protocol="uart")
        assert "syntha.item" in p_csv.read_text(encoding="utf-8")
        assert "syntha.item" in p_json.read_text(encoding="utf-8")
        assert "UART" in p_md.read_text(encoding="utf-8")  # md 用呈现名（ADR-013）

        # graph_kind=chained 渲染路由（数字源直达时序）
        png, table = services.render_timing(st, None, None, 60, 150,
                                            None, protocol="synthb")
        assert Path(png).is_file() and table.strip()

    def test_runner_fingerprint_chain_propagation(self, synth, tmp_path):
        from decodehub.app import runner
        from decodehub.app.config import RunSpec
        from decodehub.app.profile import LockSpec

        f = tmp_path / "x.csv"
        f.write_bytes(b"1")
        run = RunSpec(name="r")
        files = {"cap1": f}

        def fps_of(uart_params: dict, syntha_params: dict) -> dict:
            locks = [LockSpec(source="cap1", protocol="uart", params=uart_params),
                     LockSpec(source="cap1", protocol="syntha", params=syntha_params)]
            fps, deps, _src, _up = runner._sink_fingerprints(run, locks, files)
            return fps, deps

        base, deps = fps_of({"baud": 115200}, {})
        assert set(deps["cap1|syntha"]) == {"cap1"}  # 同源：源依赖不变
        # 上游参数变 → 下游指纹失效
        uart_changed, _ = fps_of({"baud": 9600}, {})
        assert uart_changed["cap1|syntha"] != base["cap1|syntha"]
        # 仅下游自身参数变 → 上游指纹不动
        self_changed, _ = fps_of({"baud": 115200}, {"prefix": "z"})
        assert self_changed["cap1|uart"] == base["cap1|uart"]
        assert self_changed["cap1|syntha"] != base["cap1|syntha"]


# ---------------------------------------------------------------- MCP 路径 ---


def _text(result) -> str:
    return "".join(c.text for c in result.content if c.type == "text")


@pytest.mark.anyio
async def test_mcp_chain_lock_keeps_progressive_disclosure(synth, tmp_path,
                                                           monkeypatch):
    """MCP lock_protocol 路径链式锁定可用；三阶段工具数不被链式锁定破坏。"""
    from mcp import ClientSession
    from mcp.shared.memory import create_connected_server_and_client_session

    from decodehub.mcp_server import tools as mcp_tools
    from decodehub.mcp_server.server import build_server

    # 真实链式协议（如将来的 ipv4）在 import 期即注册、自动进协议枚举；
    # 合成协议是测试期注册的，这里把枚举补上一项模拟同一时机。
    schema = mcp_tools.TOOLS_BY_NAME["lock_protocol"].schema
    saved_enum = list(schema["properties"]["protocol"]["enum"])
    schema["properties"]["protocol"]["enum"] = saved_enum + ["syntha"]
    try:
        monkeypatch.chdir(tmp_path)
        p = tmp_path / "cap.csv"
        save_kingst_csv(encode_uart(b"CHAIN", baud=115200), p)

        async with create_connected_server_and_client_session(build_server()) as client:
            await client.call_tool("lock_source", {"path": str(p)})
            await client.call_tool("lock_protocol", {"protocol": "uart"})
            n_ready = len(mcp_tools.TOOLS)  # READY 工具总数（门禁按阶段过滤）
            res = await client.call_tool("lock_protocol", {"protocol": "syntha"})
            assert "上游 `cap|uart`" in _text(res)
            tools = await client.list_tools()
            assert len(tools.tools) == n_ready  # 渐进式暴露：链式锁不新增/减少工具
            res = await client.call_tool("run_decode", {})
            assert "解码完成" in _text(res)
            res = await client.call_tool("get_events", {"protocol": "syntha"})
            assert "syntha.item" in _text(res)
    finally:
        schema["properties"]["protocol"]["enum"] = saved_enum
