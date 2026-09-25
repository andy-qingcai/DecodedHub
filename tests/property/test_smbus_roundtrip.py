"""SMBus 往返属性测试（矩阵 SMB1，docs/60-testing.md）。

随机操作矩阵：全操作词表 × pec on/off × 随机 addr/command/data，沿
``encode_smbus → encode_i2c → i2c 解码 → smbus 解码`` 往返零误差。
已知字节级歧义（protocols/smbus/README.md 假设 A1）在生成器轴上避让：
block_read 的 count=3 仅在带 PEC 生成时使用（PEC 判别可还原）；count=1
与 word 线上全同，合成端直接拒绝。
"""

from __future__ import annotations

import random

import pytest

from decodehub.decode.protocols.i2c.decode import I2cDecodeNode
from decodehub.decode.protocols.i2c.encode import encode_i2c
from decodehub.decode.protocols.smbus.decode import SmbusDecodeNode
from decodehub.decode.protocols.smbus.encode import encode_smbus


def _norm(decl: dict, params: dict) -> dict:
    return {k: (p.coerce(params[k]) if k in params else p.default)
            for k, p in decl.items()}


def _decode(wave, pec: str):
    i2c_events = I2cDecodeNode().run(
        {"in": wave}, _norm(I2cDecodeNode.PARAMS, {}))["out"]
    return SmbusDecodeNode().run(
        {"in": i2c_events}, _norm(SmbusDecodeNode.PARAMS, {"pec": pec}))["out"]


def _transactions(events):
    return [e for e in events if e.kind == "smbus.transaction"]


def _assert_lossless(txns, events, *, pec_mode):
    assert len(events) == len(txns)
    for t, ev in zip(txns, events):
        assert ev.op == t["op"], (t, ev.op)
        assert ev.addr == t["addr"], (t, ev.addr)
        assert ev.command == t.get("command"), (t, ev.command)
        assert ev.data == t.get("data", []), (t, ev.data)
        assert ev.errors == [], (t, ev.errors)
        assert ev.pec_ok is (True if pec_mode == "on" else None)
        ev.to_dict()  # 事件契约：过 schema 校验
    assert all(a.t_start <= b.t_start for a, b in zip(events, events[1:]))


def _random_txn(rng: random.Random, op: str, addr: int) -> dict:
    t: dict = {"op": op, "addr": addr}
    if op != "receive_byte":
        t["command"] = rng.randrange(256)
    edge = rng.choice((0x00, 0xFF, 0x55, 0xAA))
    if op == "send_byte":
        return t
    if op in ("write_byte", "read_byte", "receive_byte"):
        t["data"] = [rng.choice((edge, rng.randrange(256)))]
    elif op in ("write_word", "read_word"):
        t["data"] = [rng.choice((edge, rng.randrange(256))),
                     rng.choice((edge, rng.randrange(256)))]
    elif op == "process_call":
        t["data"] = [rng.randrange(256) for _ in range(4)]
    else:  # block_write / block_read
        n = rng.choice((2, 3, 4, 17, 31, 32))
        t["data"] = [rng.choice((edge, rng.randrange(256))) for _ in range(n)]
    return t


class TestSmbusRoundTrip:
    def test_smb1_all_ops_pec_on_off(self):
        ops = ["send_byte", "receive_byte", "write_byte", "read_byte",
               "write_word", "read_word", "process_call",
               "block_write", "block_read"]
        rng = random.Random(20260926)
        for op in ops:
            for pec in (True, False):
                txns = [_random_txn(rng, op, addr=rng.randrange(0x08, 0x78))
                        for _ in range(4)]
                wave = encode_i2c(encode_smbus(txns, pec=pec))
                evts = _transactions(_decode(wave, "on" if pec else "off"))
                _assert_lossless(txns, evts, pec_mode="on" if pec else "off")

    def test_smb1_freq_matrix(self):
        rng = random.Random(7)
        txns = [{"op": "write_word", "addr": 0x40, "command": 0x07,
                 "data": [rng.randrange(256), rng.randrange(256)]}]
        for freq in (50e3, 100e3, 400e3):
            wave = encode_i2c(encode_smbus(txns, pec=True), freq=freq)
            (_assert_lossless(txns, _transactions(_decode(wave, "on")),
                              pec_mode="on"))

    def test_smb1_boundary_values(self):
        txns = [
            {"op": "write_word", "addr": 0x08, "command": 0x00, "data": [0x00, 0x00]},
            {"op": "write_word", "addr": 0x77, "command": 0xFF, "data": [0xFF, 0xFF]},
            {"op": "process_call", "addr": 0x63, "command": 0x55,
             "data": [0x00, 0xFF, 0x55, 0xAA]},
            {"op": "block_write", "addr": 0x10, "command": 0x46, "data": [0xAA] * 32},
            {"op": "block_read", "addr": 0x10, "command": 0x47,
             "data": [0x55, 0x00, 0xFF] * 10 + [0x00, 0x11]},  # 32 字节
        ]
        wave = encode_i2c(encode_smbus(txns, pec=True))
        _assert_lossless(txns, _transactions(_decode(wave, "on")), pec_mode="on")

    def test_pec_discriminates_block_count3_from_process_call(self):
        """带 PEC 总线上 block_read(count=3) 与 process_call 形状共存可判别
        （PEC 覆盖布局不同）；无 PEC 生成时按固定形状优先归类（README A1）。"""
        block = {"op": "block_read", "addr": 0x50, "command": 0x31,
                 "data": [9, 8, 7]}
        evts = _transactions(_decode(encode_i2c(encode_smbus([block], pec=True)), "on"))
        assert (evts[0].op, evts[0].data, evts[0].pec_ok) == \
            ("block_read", [9, 8, 7], True)
        # 无 PEC 生成 → 线上与 process_call 全同 → 按固定形状优先归类（文档化）
        evts = _transactions(_decode(encode_i2c(encode_smbus([block], pec=False)), "off"))
        assert (evts[0].op, evts[0].data) == ("process_call", [3, 9, 8, 7])

    def test_auto_mode_detects_pec_and_passes_clean_traffic(self):
        """auto：带 PEC 事务 pec_ok=True；无 PEC 事务零误报直通。"""
        pecd = [{"op": "write_word", "addr": 0x48, "command": 0x10,
                 "data": [0x34, 0x12]}]
        clean = [{"op": "write_word", "addr": 0x48, "command": 0x10,
                  "data": [0x34, 0x12]}]
        evts = _transactions(_decode(encode_i2c(encode_smbus(pecd, pec=True)), "auto"))
        assert evts[0].pec_ok is True and evts[0].data == [0x34, 0x12]
        evts = _transactions(_decode(encode_i2c(encode_smbus(clean, pec=False)), "auto"))
        assert evts[0].pec_ok is None and evts[0].errors == []

    def test_auto_flipped_pec_reports_error(self):
        """auto 下 PEC 损坏：带/不带 PEC 均不可归类 → errors=["pec"]。"""
        txns = [{"op": "process_call", "addr": 0x4E, "command": 0x22,
                 "data": [0x11, 0x22, 0x33, 0x44]}]
        i2c_txns = encode_smbus(txns, pec=True)
        i2c_txns[1]["data"][-1] ^= 0x01
        evts = _transactions(_decode(encode_i2c(i2c_txns), "auto"))
        assert "pec" in evts[0].errors and evts[0].pec_ok is False

    def test_encoder_fail_fast(self):
        with pytest.raises(ValueError, match="未知 SMBus 操作"):
            encode_smbus([{"op": "quick", "addr": 0x50, "command": 0x00}])
        with pytest.raises(ValueError, match="count=1"):
            encode_smbus([{"op": "block_write", "addr": 0x50, "command": 0x30,
                           "data": [7]}])
        with pytest.raises(ValueError, match="count=1"):
            encode_smbus([{"op": "block_read", "addr": 0x50, "command": 0x30,
                           "data": [7]}])
        with pytest.raises(ValueError, match="载荷须恰 2 字节"):
            encode_smbus([{"op": "write_word", "addr": 0x50, "command": 0x30,
                           "data": [7]}])
        with pytest.raises(ValueError, match="32"):
            encode_smbus([{"op": "block_write", "addr": 0x50, "command": 0x30,
                           "data": [0] * 33}])

    def test_final_nack_flows_through(self):
        txns = [{"op": "read_byte", "addr": 0x2A, "command": 0x01,
                 "data": [0xCD], "final_nack": True}]
        evts = _transactions(_decode(encode_i2c(encode_smbus(txns, pec=True)), "on"))
        assert evts[0].op == "read_byte" and "nack" in evts[0].errors
        assert evts[0].pec_ok is True
