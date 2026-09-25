"""SMBus 分层链全链路测试（ADR-027，矩阵 SMB2/SMB3）。

真实协议链：SMBus 事务 → encode_smbus → i2c 事务结构 → encode_i2c 波形 →
Kingst CSV → 会话（ingest → lock i2c → lock smbus）→ run_decode 图路径解码
→ smbus.transaction 逐字段无损断言。错误注入：PEC 字节翻转（auto）、
block 长度 33、波形截断（truncated）、读末字节 NACK（透传）。
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from decodehub.app import services
from decodehub.app.session import SessionState
from decodehub.decode.bindings import UP_PREFIX, graph_fingerprint
from decodehub.decode.protocols.i2c.encode import encode_i2c
from decodehub.decode.protocols.smbus.encode import encode_smbus
from decodehub.decode.synth import save_kingst_csv
from decodehub.shared.errors import ProtocolLockError
from decodehub.shared.waves import DigitalWave

# 代表性事务全集（覆盖操作词表；block count 取 2/4/32，count=1/3 的
# 形状歧义见 protocols/smbus/README.md 假设 A1——PEC 判别用例单独覆盖）
TXNS = [
    {"op": "send_byte", "addr": 0x20, "command": 0x0F},
    {"op": "receive_byte", "addr": 0x20, "data": [0x5A]},
    {"op": "write_byte", "addr": 0x2A, "command": 0x01, "data": [0xAB]},
    {"op": "read_byte", "addr": 0x2A, "command": 0x01, "data": [0xCD]},
    {"op": "write_word", "addr": 0x48, "command": 0x10, "data": [0x34, 0x12]},
    {"op": "read_word", "addr": 0x48, "command": 0x10, "data": [0x78, 0x56]},
    {"op": "process_call", "addr": 0x4E, "command": 0x22,
     "data": [0x11, 0x22, 0x33, 0x44]},
    {"op": "block_write", "addr": 0x50, "command": 0x30, "data": [1, 2, 3, 4, 5]},
    {"op": "block_read", "addr": 0x50, "command": 0x31, "data": [6, 7, 8, 9]},
    {"op": "block_write", "addr": 0x53, "command": 0x34, "data": [0xAA] * 32},
]


def _write_capture(tmp_path, i2c_txns, name="cap1.csv") -> SessionState:
    p = tmp_path / name
    save_kingst_csv(encode_i2c(i2c_txns), p)
    st = SessionState()
    services.ingest(st, str(p), None, None)
    return st


def _transactions_of(report):
    return [e for e in report.events if e.kind == "smbus.transaction"]


def _assert_lossless(txns, events, *, expect_pec):
    assert len(events) == len(txns)
    for t, ev in zip(txns, events):
        assert ev.op == t["op"]
        assert ev.addr == t["addr"] & 0x7F
        assert ev.command == t.get("command")
        assert ev.data == t.get("data", [])
        assert ev.errors == []
        assert ev.pec_ok is (True if expect_pec else None)
        ev.to_dict()  # 事件契约：过 schema 校验
    # 全局时间有序（Saleae 不变量）
    assert all(a.t_start <= b.t_start for a, b in zip(events, events[1:]))


class TestChainGraphPath:
    def test_full_chain_roundtrip_lossless(self, tmp_path):
        st = _write_capture(tmp_path, encode_smbus(TXNS, pec=True))
        services.lock_protocol(st, "i2c", {}, None)
        plan, _graph = services.lock_protocol(st, "smbus", {"pec": "on"}, None)
        assert "上游" in plan  # 锁定回执呈现上游引用
        services.run_decode(st, None, None)

        # 两层报告并存于同一源（ADR-027 分路语义）
        assert set(st.reports) == {"cap1|i2c", "cap1|smbus"}
        lk = st.locks["cap1|smbus"]
        assert lk.graph_kind == "chained"
        assert lk.upstream_key == "cap1|i2c"
        assert lk.upstream_fp == graph_fingerprint(st.locks["cap1|i2c"].graph)
        # 注入映射整体继承自上游锁（带前缀）
        assert lk.source_inputs == {
            f"{UP_PREFIX}{nid}": a
            for nid, a in st.locks["cap1|i2c"].source_inputs.items()}
        # 内嵌克隆：smbus 图含上游 i2c 解码节点
        assert f"{UP_PREFIX}i2c_decode" in lk.graph.nodes

        _assert_lossless(TXNS, _transactions_of(st.reports["cap1|smbus"]),
                         expect_pec=True)
        # 上游 i2c 报告照常存在（两层事件并存）
        assert any(e.kind == "i2c.transfer" for e in st.reports["cap1|i2c"].events)

    def test_chain_requires_i2c_locked_first(self, tmp_path):
        st = _write_capture(tmp_path, encode_smbus(TXNS, pec=True))
        with pytest.raises(ProtocolLockError, match="上游尚未"):
            services.lock_protocol(st, "smbus", {}, None)

    def test_profile_roundtrip_rebuilds_chain(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        st = _write_capture(tmp_path, encode_smbus(TXNS, pec=True))
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "on"}, None)
        services.save_profile(st, "smbus-proj", "")

        data = json.loads(
            (tmp_path / "profiles" / "smbus-proj.json").read_text(encoding="utf-8"))
        lock = next(l for l in data["locks"] if l["protocol"] == "smbus")
        assert lock["params"]["i2c_source"] == "cap1|i2c"  # 上游引用随 params 固化

        st2 = SessionState()
        services.open_project(st2, "smbus-proj", {"cap1": str(tmp_path / "cap1.csv")})
        services.run_decode(st2, None, None)
        assert st2.locks["cap1|smbus"].upstream_key == "cap1|i2c"
        _assert_lossless(TXNS, _transactions_of(st2.reports["cap1|smbus"]),
                         expect_pec=True)


class TestErrorInjection:
    def test_flipped_pec_reports_error_without_interruption(self, tmp_path):
        txns = [
            {"op": "process_call", "addr": 0x4E, "command": 0x22,
             "data": [0x11, 0x22, 0x33, 0x44]},
            {"op": "write_byte", "addr": 0x2A, "command": 0x01, "data": [0xAB]},
        ]
        i2c_txns = encode_smbus(txns, pec=True)
        i2c_txns[1]["data"][-1] ^= 0x01  # 翻转 process_call 的 PEC（读 phase 末字节）
        st = _write_capture(tmp_path, i2c_txns)
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "auto"}, None)
        services.run_decode(st, None, None)

        evts = _transactions_of(st.reports["cap1|smbus"])
        assert [e.op for e in evts] == [None, "write_byte"]  # 缺陷不中断后续
        assert "pec" in evts[0].errors and evts[0].pec_ok is False
        assert evts[1].errors == []

    def test_block_len_over_32(self, tmp_path):
        # 手工构造 count=33 的线上传输（编码端按 SMBus 上限 fail fast）
        bad = [{"addr": 0x2D, "read": False,
                "data": [0x0F, 33] + list(range(33))}]
        st = _write_capture(tmp_path, bad)
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "off"}, None)
        services.run_decode(st, None, None)
        (ev,) = _transactions_of(st.reports["cap1|smbus"])
        assert ev.op is None and "block_len" in ev.errors
        assert ev.command == 0x0F and len(ev.data) == 34  # 字节照实呈现（含 count 字节）

    def test_read_side_block_len_over_32(self, tmp_path):
        bad = [{"addr": 0x2D, "read": True,
                "data": [0x0F, 40] + list(range(40))}]  # 组合事务合并形状
        st = _write_capture(tmp_path, bad)
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "off"}, None)
        services.run_decode(st, None, None)
        (ev,) = _transactions_of(st.reports["cap1|smbus"])
        assert "block_len" in ev.errors

    def test_truncated_transfer(self, tmp_path):
        i2c_txns = encode_smbus(TXNS, pec=True)
        wave = encode_i2c(i2c_txns)
        # 在末尾倒数第 3 个跳变处截断 → 最后一笔事务无 STOP
        mask = wave.edges_t < float(wave.edges_t[-3])
        cut = float(wave.edges_t[-3]) + 1e-5
        truncated = DigitalWave(
            channels=wave.channels, initial=wave.initial, t_start=wave.t_start,
            edges_t=wave.edges_t[mask], edges_levels=wave.edges_levels[mask],
            t_end=cut)
        p = tmp_path / "cap1.csv"
        save_kingst_csv(truncated, p)
        st = SessionState()
        services.ingest(st, str(p), None, None)
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "on"}, None)
        services.run_decode(st, None, None)

        evts = _transactions_of(st.reports["cap1|smbus"])
        assert len(evts) == len(TXNS)
        assert all("truncated" not in e.errors for e in evts[:-1])
        assert "truncated" in evts[-1].errors  # 末笔无 STOP → 透传 truncated
        _assert_lossless(TXNS[:-1], evts[:-1], expect_pec=True)

    def test_nack_passthrough_from_upstream_acks(self, tmp_path):
        txns = [{"op": "read_byte", "addr": 0x2A, "command": 0x01,
                 "data": [0xCD], "final_nack": True}]
        st = _write_capture(tmp_path, encode_smbus(txns, pec=True))
        services.lock_protocol(st, "i2c", {}, None)
        services.lock_protocol(st, "smbus", {"pec": "on"}, None)
        services.run_decode(st, None, None)
        (ev,) = _transactions_of(st.reports["cap1|smbus"])
        assert ev.op == "read_byte" and ev.data == [0xCD]
        assert "nack" in ev.errors  # 上游 acks 逐字节透传
        assert ev.pec_ok is True  # PEC 数值不受 NACK 影响
