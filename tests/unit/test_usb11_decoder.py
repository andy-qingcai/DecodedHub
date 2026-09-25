"""USB 1.1 解码单元测试：CRC 独立锚点、PID 表、配置错误、SE1/垃圾鲁棒性。"""

import pytest

from decodehub.decode.protocols.usb11.bitops import (J, K, SE0, SE1, PID_NIBBLE,
                                                     PID_NAMES, crc16, crc5,
                                                     levels_to_state,
                                                     line_levels, lsb_bits,
                                                     msb_bits, msb_val,
                                                     pid_class)
from decodehub.decode.protocols.usb11.decode import (Usb11DecodeNode,
                                                     _merge_states)
from decodehub.decode.protocols.usb11.encode import encode_usb11
from decodehub.decode.protocols.usb11.events import Usb11Event
from decodehub.decode.protocols.usb11.bitops import NOMINAL_BIT_T


def _params(**overrides):
    params = {name: d.default for name, d in Usb11DecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run(wave, **overrides):
    return Usb11DecodeNode().run({"in": wave}, _params(**overrides))["out"]


def wave_of(states, bt, speed="fs"):
    """抽象线状态序列 → 差分双通道波形（每状态 1 个位时间；手工造波用）。"""
    fs = speed == "fs"
    segs: list[tuple[float, int]] = []
    lv = line_levels(states[0], fs)
    cur = lv[0] | lv[1] << 1
    for k, s in enumerate(states):
        l = line_levels(s, fs)
        snap = l[0] | l[1] << 1
        if snap != cur:
            segs.append((k * bt, snap))
            cur = snap
    last = line_levels(states[-1], fs)
    from decodehub.shared import DigitalWave

    return DigitalWave.from_segments(("D+", "D-"),
                                     line_levels(states[0], fs)[0],
                                     segs, t_end=len(states) * bt)


# ---- 独立锚点：CRC 不依赖编码器自证 ----------------------------------------

def test_crc5_anchor_hand_derived():
    """11 位全零域（addr=0/endp=0 token）的 CRC5，按 USB 规范 LFSR 逐步手算：

    init 11111，poly x⁵+x²+1（0x05），11 个数据位 0 逐拍：
    11011 → 10011 → 00011 → 00110 → 01100 → 11000 → 10101 → 01111
    → 11110 → 11001 → 10111，余数 0x17；上线值 = 取反 = 0x08（0b01000），
    MSB 先行 = 位 0,1,0,0,0。
    """
    assert crc5([0] * 11) == 0x17
    assert msb_bits(~0x17 & 0x1F, 5) == [0, 1, 0, 0, 0]
    # 解码端重组：MSB 先行接收值 == 上线值
    assert msb_val([0, 1, 0, 0, 0]) == (~crc5([0] * 11)) & 0x1F


def test_crc16_anchor_standard_check_value():
    """CRC-16/USB 标准校验值："123456789"（线上序 = 每字节 LSB 先行）
    → 取反后上线值 0xB4C8（catalog CRC-16/USB check）。"""
    payload: list[int] = []
    for ch in b"123456789":
        payload += lsb_bits(ch, 8)
    assert ~crc16(payload) & 0xFFFF == 0xB4C8


def test_crc5_roundtrip_on_boundary_domains():
    """全 0 / 全 1 域的 CRC5 闭环（编码/解码同锚于上线约定）。"""
    for field in ([0] * 11, [1] * 11, [0, 1] * 5 + [1]):
        wire = msb_bits(~crc5(field) & 0x1F, 5)
        assert msb_val(wire) == (~crc5(field)) & 0x1F


# ---- PID 表与分类 -----------------------------------------------------------

def test_pid_table_matches_spec_bytes():
    """PID 反码字节对齐 USB 1.1 规范表 8-1（任务/规范给定的线上字节）。"""
    spec = {"IN": 0x69, "OUT": 0xE1, "SETUP": 0x2D, "SOF": 0xA5,
            "DATA0": 0xC3, "DATA1": 0x4B, "DATA2": 0x87, "MDATA": 0x0F,
            "ACK": 0xD2, "NAK": 0x5A, "STALL": 0x1E, "NYET": 0x96,
            "PRE": 0x3C}
    for name, byte in spec.items():
        nib = PID_NIBBLE[name]
        assert nib | (~nib & 0xF) << 4 == byte
        assert PID_NAMES[nib] == name
    assert pid_class("IN") == "token" and pid_class("SOF") == "sof"
    assert pid_class("DATA2") == "data" and pid_class("ACK") == "handshake"
    assert pid_class(None) is None


def test_line_state_polarity_mapping():
    """FS：J = D+ 高；LS：J = D− 高；SE0/SE1 与速率无关。"""
    assert line_levels(J, True) == (1, 0) and line_levels(K, True) == (0, 1)
    assert line_levels(J, False) == (0, 1) and line_levels(K, False) == (1, 0)
    assert line_levels(SE0, True) == (0, 0) and line_levels(SE1, False) == (1, 1)
    assert levels_to_state(1, 0, True) == J and levels_to_state(1, 0, False) == K
    assert levels_to_state(0, 0, True) == SE0 and levels_to_state(1, 1, True) == SE1


# ---- 配置错误 fail fast ------------------------------------------------------

def test_config_errors_fail_fast():
    wave = encode_usb11([{"type": "handshake", "pid": "ACK"}])
    with pytest.raises(ValueError, match="D−"):
        run(wave, dm="不存在")
    with pytest.raises(ValueError, match="D\\+"):
        run(wave, dp="不存在")
    with pytest.raises(ValueError, match="不同"):
        run(wave, dm="D+")
    with pytest.raises(ValueError):
        encode_usb11([{"type": "token", "pid": "IN", "addr": 200, "endp": 0}])
    with pytest.raises(ValueError):
        encode_usb11([{"type": "sof", "frame": 3000}])
    with pytest.raises(ValueError):
        encode_usb11([{"type": "data", "data": list(range(1024))}])
    with pytest.raises(ValueError):
        encode_usb11([{"type": "handshake", "pid": "BOGUS"}])
    with pytest.raises(ValueError):
        encode_usb11([{"type": "wat"}])


# ---- SE1 / 未知 PID / 垃圾鲁棒性（信号缺陷 = 事件字段，不抛异常）------------

def test_se1_run_emits_single_warn():
    bt = NOMINAL_BIT_T["fs"]
    states = [J] * 4 + [SE1] * 3 + [J] * 10   # 空闲中插入一段非法 SE1
    evs = run(wave_of(states, bt))
    assert len(evs) == 1 and evs[0].kind == "usb11.warn"
    assert evs[0].errors == ["se1"] and evs[0].ann_class == "warn"
    # 游程跨度 = SE1 起点至回 J（连续游程合并为一次告警）
    assert abs(evs[0].t_start - 4 * bt) < 1e-12
    assert abs(evs[0].t_end - 7 * bt) < 1e-12


def test_unknown_pid_with_valid_complement_is_flagged():
    bt = NOMINAL_BIT_T["fs"]
    nib = 0x8                                          # 保留值（反码 0x7 合法）
    byte = nib | (~nib & 0xF) << 4
    bits = lsb_bits(byte, 8)
    states = [J] * 4 + [K, J, K, J, K, J, K, K]
    cur = K
    for b in bits:
        if b == 0:
            cur = J if cur == K else K
        states.append(cur)
    states += [SE0, SE0] + [J] * 8
    evs = run(wave_of(states, bt))
    assert len(evs) == 1 and evs[0].kind == "usb11.warn"
    assert evs[0].errors == ["pid"] and evs[0].pid_byte == byte


def test_garbage_stream_never_raises():
    """随机翻转码流：无异常、无包级误报（SYNC 校验拒绝），事件全局有序。"""
    import random

    rng = random.Random(99)
    bt = NOMINAL_BIT_T["fs"]
    for _ in range(20):
        n = rng.randint(30, 200)
        cur = rng.choice([J, K])
        states = [cur]
        t = 0.0
        times = [0.0]
        while len(states) < n:
            t += bt * rng.choice((1, 1, 1, 2, 3))
            cur = rng.choice([J, K, SE0])
            times.append(t)
            states.append(cur)
        from decodehub.shared import DigitalWave

        segs: list[tuple[float, int]] = []
        prev = None
        for ti, s in zip(times, states):
            l = line_levels(s, True)
            snap = l[0] | l[1] << 1
            if snap != prev:
                segs.append((ti, snap))
                prev = snap
        wave = DigitalWave.from_segments(("D+", "D-"), 1, segs, t_end=t)
        evs = run(wave)
        assert all(e.kind.startswith("usb11.") for e in evs)
        assert not [e for e in evs if e.kind != "usb11.warn"]
        assert evs == sorted(evs, key=lambda e: (e.t_start, e.t_end))


def test_merge_states_drops_noop_edges_and_merges_same_time():
    """同刻双通道沿合并为一次状态跳变；未引起状态变化的沿丢弃。"""
    wave = encode_usb11([{"type": "handshake", "pid": "ACK"}])
    init, times, states = _merge_states(wave, "D+", "D-", True)
    assert init == J
    assert all(states[k] != states[k + 1] for k in range(len(states) - 1))
    assert len(times) == len(states)


def test_event_to_dict_passes_schema():
    wave = encode_usb11([{"type": "token", "pid": "IN", "addr": 1, "endp": 2},
                         {"type": "data", "data": [0xAA]}])
    evs = run(wave)
    assert [e.kind for e in evs] == ["usb11.token", "usb11.data"]
    for e in evs:
        assert isinstance(e, Usb11Event)
        d = e.to_dict()                     # schema 校验按 present 注册的字段放行
        assert d["kind"].startswith("usb11.")
        assert d["schema_version"] == "1.0"
    assert evs[0].to_dict()["addr"] == 1
    assert evs[1].to_dict()["data_bytes"] == [0xAA]
