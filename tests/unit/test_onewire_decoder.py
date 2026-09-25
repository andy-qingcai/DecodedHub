"""1-Wire 解码器单元回归（矩阵 O1–O7，docs/60-testing.md）。

覆盖独立于编码器的锚点：CRC-8 Dallas 目录值/AN27 例、独立长除实现交叉验证、
配置错误 fail fast、毛刺/复位重同步/采集尾截断的诚实降级。
"""

import random

import numpy as np
import pytest

from decodehub.decode.protocols.onewire.decode import (
    OnewireDecodeNode,
    OnewireEvent,
    crc8_dallas,
)
from decodehub.decode.protocols.onewire.encode import encode_onewire
from decodehub.decode.protocols.onewire.payload import _payload
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in OnewireDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_ow(wave, **overrides):
    return OnewireDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def bytes_of(events):
    return [e.value for e in events if e.kind == "onewire.byte"]


def resets_of(events):
    return [e for e in events if e.kind == "onewire.reset"]


def _lsb_bits(data) -> list[int]:
    return [b for v in data for b in [(v >> k) & 1 for k in range(8)]]


def _crc8_longdiv(data: bytes) -> int:
    """独立实现：逐字节异或 + 反射多项式 8 次迭代（与位流版算法结构不同）。"""
    crc = 0
    for v in data:
        crc ^= v
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8C) if crc & 1 else crc >> 1
    return crc


def test_o1_crc8_dallas_anchors():
    """CRC-8 Dallas 锚点：reveng 目录 check 值 + Maxim AN27 例 + 双实现交叉验证。"""
    assert crc8_dallas(_lsb_bits(b"123456789")) == 0xA1
    assert crc8_dallas(_lsb_bits([0x02, 0x1C, 0xB8, 0x01, 0x00, 0x00, 0x00])) == 0xA2
    rng = random.Random(7)
    for _ in range(20):
        data = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 24)))
        assert crc8_dallas(_lsb_bits(data)) == _crc8_longdiv(data)


def test_o2_channel_config_errors_fail_fast():
    wave = encode_onewire([0x55])
    with pytest.raises(ValueError, match="通道"):
        run_ow(wave, dq="NOPE")
    with pytest.raises(ValueError, match="payload"):
        encode_onewire(["junk"])
    empty = DigitalWave(channels=("DQ",), initial=1, t_start=0.0,
                        edges_t=np.array([], dtype=np.float64),
                        edges_levels=np.array([], dtype=np.uint32), t_end=1e-3)
    assert run_ow(empty) == []          # 纯空闲线：零事件、不报错
    with pytest.raises(ValueError, match="通道"):
        run_ow(empty, dq="DQ2")


def test_o3_glitch_pulses_are_ignored():
    inner = encode_onewire([0x3C], reset=False)
    offs = 200e-6 - inner.t_start
    segs = [(200e-6, 0), (200e-6 + 0.1e-6, 1)]          # 0.1µs 毛刺 < min_low 0.2µs
    segs += [(t + offs, int(l)) for t, l in zip(inner.edges_t, inner.edges_levels)]
    wave = DigitalWave.from_segments(["DQ"], 1, segs, t_end=inner.t_end + offs)
    evs = run_ow(wave)
    assert bytes_of(evs) == [0x3C]
    assert not any(e.errors for e in evs)


def test_o4_long_idle_resync_keeps_transactions_apart():
    a = encode_onewire([0x5A])
    b = encode_onewire([0xA5])
    gap = 2e-3                                          # > 自动 gap（10×slot = 600µs）
    segs = ([(t, int(l)) for t, l in zip(a.edges_t, a.edges_levels)]
            + [(t + gap, int(l)) for t, l in zip(b.edges_t, b.edges_levels)])
    wave = DigitalWave.from_segments(["DQ"], 1, segs, t_end=b.t_end + gap)
    evs = run_ow(wave)
    assert bytes_of(evs) == [0x5A, 0xA5]
    assert len(resets_of(evs)) == 2
    assert not any(e.errors for e in evs)


def test_o5_reset_discards_partial_byte():
    """复位打断半字节：静默丢弃（SWD 先例），无半截字节事件。"""
    segs = []
    t = 0.0
    for _ in range(3):                                  # 3 个写 1 时隙（半字节）
        segs.append((t, 0))
        t += 6e-6
        segs.append((t, 1))
        t += 55e-6
    segs.append((t, 0))                                 # 复位（无 presence）
    t += 480e-6
    segs.append((t, 1))
    t += 480e-6
    wave = DigitalWave.from_segments(["DQ"], 1, segs, t_end=t)
    evs = run_ow(wave)
    rs = resets_of(evs)
    assert len(rs) == 1 and rs[0].presence is False and rs[0].errors == ["no_presence"]
    assert bytes_of(evs) == []


def test_o6_tail_truncation_honest_degradation():
    w = encode_onewire([0x5A, 0x3C])          # 前导空闲 60µs + 复位 960µs → 字节 2 自 1658µs
    m = w.edges_t < 1658e-6 + 4 * 61e-6                  # 第 2 字节只剩前 4 个时隙
    cut = DigitalWave(channels=w.channels, initial=w.initial, t_start=w.t_start,
                      edges_t=w.edges_t[m], edges_levels=w.edges_levels[m],
                      t_end=1658e-6 + 4 * 61e-6)
    evs = run_ow(cut)
    assert [e.value for e in evs if e.kind == "onewire.byte" and not e.errors] == [0x5A]
    tail = [e for e in evs if e.kind == "onewire.byte" and e.errors]
    assert len(tail) == 1
    assert tail[0].errors == ["truncated"] and len(tail[0].bits) == 4

    w2 = encode_onewire([0x55, {"rom": (0x28, 1)}])
    m2 = w2.edges_t < 2000e-6                           # ROM 位流中途截断
    cut2 = DigitalWave(channels=w2.channels, initial=w2.initial, t_start=w2.t_start,
                       edges_t=w2.edges_t[m2], edges_levels=w2.edges_levels[m2],
                       t_end=2000e-6)
    evs2 = run_ow(cut2)
    roms = [e for e in evs2 if e.kind == "onewire.rom"]
    assert len(roms) == 1 and roms[0].errors == ["truncated"]


def test_o7_param_declarations_have_docs():
    node = OnewireDecodeNode()
    assert node.TYPE == "onewire_decode"
    assert OnewireDecodeNode.INPUTS == {"in": "digital"}
    assert OnewireDecodeNode.OUTPUTS == {"out": "events"}
    for name, p in OnewireDecodeNode.PARAMS.items():
        assert p.doc, f"参数 {name} 缺 doc"


def test_payload_extractor_lsb_bit_order():
    """ADR-016 钩子：byte/rom 的 bits → 字节按 LSB 先行小端打包。"""
    ev = OnewireEvent("onewire.byte", 0.0, 1e-4, "x",
                      value=0x42, bits=[0, 1, 0, 0, 0, 0, 1, 0], direction="write")
    assert _payload(ev) == b"\x42"
    rom_bits = [0, 1, 0, 0, 0, 0, 1, 0] * 8             # 64 位全 0x42 字节模式
    ev_rom = OnewireEvent("onewire.rom", 0.0, 1e-3, "x",
                          bits=list(rom_bits), direction="write")
    assert _payload(ev_rom) == b"\x42" * 8
    trip = []
    for b in [0, 1, 0, 0, 0, 0, 1, 0]:                  # search：三元组流取每 3 位首位
        trip += [b, 1 - b, b]
    ev_search = OnewireEvent("onewire.rom", 0.0, 1e-3, "x",
                             bits=trip, direction="search")
    assert _payload(ev_search) == b"\x42"
    assert _payload(OnewireEvent("onewire.reset", 0.0, 1e-3, "x")) is None
