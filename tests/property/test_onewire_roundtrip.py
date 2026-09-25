"""1-Wire 往返属性测试（矩阵 O8–O16，docs/60-testing.md）。

核心不变量：decode(encode(payload, cfg+扰动), cfg) == payload（含扰动容差）。
注意：随机数据避开 ROM 命令字节 0x33/0x55/0xF0——解码按命令上下文开 ROM 窗口，
数据流中出现它们会吞掉后续字节（协议固有的上下文歧义，README 已声明）。
"""

import random

import pytest

from decodehub.decode.nodes.slicer import SlicerNode
from decodehub.decode.protocols.onewire.decode import (
    OnewireDecodeNode,
    crc8_dallas,
)
from decodehub.decode.protocols.onewire.encode import encode_onewire
from decodehub.decode.synth import analogify

SEED = 20260926


# ------------------------------------------------------------ 本地便捷设施 --

def _params(**overrides):
    params = {name: decl.default for name, decl in OnewireDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_ow(wave, **overrides):
    return OnewireDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def bytes_of(events):
    return [e.value for e in events if e.kind == "onewire.byte"]


def roms_of(events):
    return [e for e in events if e.kind == "onewire.rom"]


def resets_of(events):
    return [e for e in events if e.kind == "onewire.reset"]


def _lsb(bits):
    v = 0
    for k, b in enumerate(bits):
        v |= (b & 1) << k
    return v


def _rom8(family, serial):
    """(family, serial) → 线上 8 字节（family + 序列小端 + CRC-8），测试独立展开。"""
    head = [family & 0xFF] + [(serial >> (8 * k)) & 0xFF for k in range(6)]
    bits = [b for v in head for b in [(v >> k) & 1 for k in range(8)]]
    return head + [crc8_dallas(bits)]


def _rom_int(family, serial):
    rom8 = _rom8(family, serial)
    return rom8[0] | (rom8[1] << 8) | (rom8[2] << 16) | (rom8[3] << 24) \
        | (rom8[4] << 32) | (rom8[5] << 40) | (rom8[6] << 48) | (rom8[7] << 56)


def _rand_data(rng, n):
    """边界值 + 随机数据；避开 ROM 命令字节（0x33/0x55/0xF0）。"""
    specials = [0x00, 0x01, 0xAA, 0xFF, 0x7F, 0x80, 0xFE, 0xCC, 0xA5]
    out = []
    while len(out) < n:
        v = (rng.choice(specials) if rng.random() < 0.4 else rng.randrange(256))
        if v not in (0x33, 0x55, 0xF0):
            out.append(v)
    return out


# --------------------------------------------------------------- 矩阵用例 --

def test_o8_reset_match_rom_random_matrix():
    """复位 + Match ROM + 随机数据 ×标准/overdrive：字节/ROM/family/serial 零误差。"""
    for overdrive in (False, True):
        rng = random.Random(SEED)
        for _ in range(5):
            family = rng.choice([0x01, 0x28, 0x2D, 0xFF])
            serial = rng.getrandbits(48)
            data = _rand_data(rng, rng.randrange(3, 12))
            payload = [0x55, {"rom": (family, serial)}, *data]
            evs = run_ow(encode_onewire(payload, overdrive=overdrive),
                         overdrive=overdrive)
            assert bytes_of(evs) == [0x55, *_rom8(family, serial), *data]
            resets = resets_of(evs)
            assert len(resets) == 1
            assert resets[0].presence and not resets[0].errors
            assert resets[0].low_s >= 300e-6 / (10 if overdrive else 1)
            r = roms_of(evs)
            assert len(r) == 1
            assert r[0].errors == [] and r[0].direction == "write"
            assert (r[0].family, r[0].serial) == (family, serial)
            assert r[0].rom == _rom_int(family, serial)
            assert not any(e.errors for e in evs)
            ts = [(e.t_start, e.t_end) for e in evs]
            assert ts == sorted(ts)


def test_o9_stream_without_reset():
    evs = run_ow(encode_onewire([0xCC, 0x44, 0x2C], reset=False))
    assert resets_of(evs) == []
    assert bytes_of(evs) == [0xCC, 0x44, 0x2C]
    assert not any(e.errors for e in evs)


@pytest.mark.parametrize("v", [0x00, 0xFF, 0x55, 0xAA])
def test_o10_boundary_bytes(v):
    evs = run_ow(encode_onewire([v]))
    assert bytes_of(evs) == [v]
    assert not any(e.errors for e in evs)


def test_o11_read_rom_direction_roundtrip():
    family, serial = 0x28, 0x0123456789AB
    evs = run_ow(encode_onewire([0x33, {"rom_read": (family, serial)}]))
    bs = [e for e in evs if e.kind == "onewire.byte"]
    assert bs[0].value == 0x33 and bs[0].direction == "write"
    assert all(b.direction == "read" for b in bs[1:])
    assert [b.value for b in bs[1:]] == _rom8(family, serial)
    r = roms_of(evs)
    assert len(r) == 1
    assert r[0].direction == "read" and r[0].errors == []
    assert (r[0].family, r[0].serial) == (family, serial)


def test_o12_search_rom_triplet_stream():
    family, serial = 0x0B, 0xFEDCBA987654
    evs = run_ow(encode_onewire([0xF0, {"search": (family, serial)}]))
    bs = [e for e in evs if e.kind == "onewire.byte"]
    assert bs[0].value == 0xF0 and bs[0].direction == "write"
    assert len(bs) == 25 and all(b.direction == "search" for b in bs[1:])
    r = roms_of(evs)
    assert len(r) == 1
    assert r[0].direction == "search" and len(r[0].bits) == 192
    assert r[0].errors == []
    assert (r[0].family, r[0].serial) == (family, serial)
    for i in range(0, 192, 3):        # 三元组 = (位, 补, 选择)
        assert r[0].bits[i] == r[0].bits[i + 2]
        assert r[0].bits[i + 1] == 1 - r[0].bits[i]


def test_o13_no_presence_is_field_and_decode_continues():
    evs = run_ow(encode_onewire([0x55, 0x42], presence=False))
    rs = resets_of(evs)
    assert len(rs) == 1
    assert rs[0].presence is False and rs[0].errors == ["no_presence"]
    assert bytes_of(evs) == [0x55, 0x42]
    assert not any(e.errors for e in evs if e.kind == "onewire.byte")


def test_o14_rom_crc_error_injection_does_not_stop_decode():
    family, serial = 0x28, 0x1234
    evs = run_ow(encode_onewire(
        [0x55, {"rom": (family, serial), "crc_error": True}, 0x77]))
    r = roms_of(evs)
    assert len(r) == 1 and r[0].errors == ["crc"]
    assert (r[0].family, r[0].serial) == (family, serial)   # 数值照常解出
    assert bytes_of(evs)[-1] == 0x77                        # 后续字节不受影响


def test_o15_jitter_drift_tolerance():
    rng = random.Random(SEED + 1)
    data = _rand_data(rng, 8)
    payload = [0x55, {"rom": (0x2D, 0x010203040506)}, *data]
    expected = [0x55, *_rom8(0x2D, 0x010203040506), *data]
    for jitter in (0.01, 0.03, 0.05):      # 读 1 起始脉冲仅 0.033 时隙，>0.05 物理失真
        for drift in (0.0, 500.0, 2000.0):
            for overdrive in (False, True):
                wave = encode_onewire(payload, jitter_ui=jitter, drift_ppm=drift,
                                      seed=SEED + int(jitter * 1000) + int(overdrive),
                                      overdrive=overdrive)
                evs = run_ow(wave, overdrive=overdrive)
                assert bytes_of(evs) == expected, f"j={jitter} d={drift} od={overdrive}"
                assert not any(e.errors for e in evs)


def test_o16_analog_slicer_path():
    payload = [0x55, {"rom": (0x1F, 0x0000ABCD1234)}, 0xA5]
    digital = encode_onewire(payload)
    ch = analogify(digital, "DQ", fs=1e6, v_low=0.0, v_high=3.3,
                   rise_s=1e-6, noise_sigma=0.02, seed=7)
    sliced = SlicerNode().run(
        {"in": [ch]},
        {"threshold": None, "hysteresis": None, "names": []},
    )["out"]
    evs = run_ow(sliced)
    assert bytes_of(evs) == [0x55, *_rom8(0x1F, 0x0000ABCD1234), 0xA5]
    assert not any(e.errors for e in evs)
