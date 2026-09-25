"""SENT 解码器单元测试：CRC-4 锚点、间隔量化窗口、配置错误（fail fast）。"""

import pytest

from decodehub.decode.protocols.sent.decode import (
    MAX_TOLERANCE,
    NIBBLE_BASE,
    PAUSE_TICKS,
    SYNC_TICKS,
    SentDecodeNode,
    _nibble_value,
    _SHIFT4,
    crc4_sent,
)
from decodehub.decode.protocols.sent.encode import encode_sent
from decodehub.shared import DigitalWave

TICK = 3e-6


def _run_sent(wave, **params):
    decl = SentDecodeNode.PARAMS
    norm = {k: (p.coerce(params[k]) if k in params else p.default)
            for k, p in decl.items()}
    if "sent" not in params:
        norm["sent"] = wave.channels[0]
    return SentDecodeNode().run({"in": wave}, norm)["out"]


# ---------------------------------------------------------------- CRC-4 ----

def _crc4_bitwise(status, data_nibbles):
    """逐步算法参考实现（位串行：位入 LSB、移位前 MSB=1 则异或 1101、末尾取反）。
    与 decode.crc4_sent 的查表实现互为独立推导（README「编码器」小节的算法）。"""
    crc = 0x5
    for nib in (status, *data_nibbles):
        for i in (3, 2, 1, 0):
            bit = (nib >> i) & 1
            msb = (crc >> 3) & 1
            crc = ((crc << 1) & 0xF) | bit
            if msb:
                crc ^= 0xD
    return crc ^ 0xF


def test_crc4_table_matches_bitwise_reference():
    """查表实现（SHIFT4）与位串行逐步实现在全部 256 组 (crc, nibble) 上一致。"""
    for c in range(16):
        for n in range(16):
            # 单 nibble 步进等价：SHIFT4[crc] ^ nibble == 位串行 4 拍
            stepped = _SHIFT4[c] ^ n
            msb_chain = c
            for i in (3, 2, 1, 0):
                bit = (n >> i) & 1
                msb = (msb_chain >> 3) & 1
                msb_chain = ((msb_chain << 1) & 0xF) | bit
                if msb:
                    msb_chain ^= 0xD
            assert stepped == msb_chain, (c, n)
    for status in range(16):
        for data in ([0] * 6, [15] * 6, [1, 2, 3, 4, 5, 6], [9, 0, 0, 0, 0, 1]):
            assert crc4_sent(status, data) == _crc4_bitwise(status, data)


def test_crc4_anchor_vectors():
    """固定锚点向量（初值 0101、status+6 data、MSB 先行、最终取反）。"""
    vectors = [
        (0, [0, 0, 0, 0, 0, 0], 0xA),
        (15, [15, 15, 15, 15, 15, 15], 0xA),
        (5, [5, 3, 14, 5, 3, 14], 0x6),
        (0, [5, 3, 14, 5, 3, 14], 0x9),
        (3, [1, 2, 3, 4, 5, 6], 0xD),
        (12, [10, 10, 10, 10, 10, 10], 0x0),
        (9, [15, 0, 0, 0, 0, 1], 0x4),
    ]
    for status, data, expect in vectors:
        assert crc4_sent(status, data) == expect, (status, data)


# ------------------------------------------------------- 间隔量化窗口 ----

def test_nibble_quantization_window():
    """±tol 容差带重叠 → 最近 tick 量化；12–27 档外（30/56/垃圾）判无效。"""
    tol = 0.2
    for k in range(NIBBLE_BASE, NIBBLE_BASE + 16):
        for off in (-0.45, -0.2, 0.0, 0.2, 0.45):  # ±0.5 tick 内最近量化稳定
            w = (k + off) * TICK
            assert _nibble_value(w, TICK, tol) == k - NIBBLE_BASE, (k, off)
    # 垃圾/pause 间隔：非 12–27 档或偏离任何整数档超容差
    for w in (0.0, -1e-6, 11.0 * TICK, 28.4 * TICK, 30.0 * TICK,
              40.0 * TICK, SYNC_TICKS * TICK, 300 * TICK):
        assert _nibble_value(w, TICK, tol) is None, w


def test_sync_pause_windows_disjoint():
    """容差上限保证 sync/nibble/pause 三档间隔窗口互不重叠。"""
    for tol in (0.1, 0.2, MAX_TOLERANCE - 0.01):
        nib_hi = (NIBBLE_BASE + 15) * (1 + tol)
        sync_lo = SYNC_TICKS * (1 - tol)
        sync_hi = SYNC_TICKS * (1 + tol)
        pause_lo = PAUSE_TICKS * (1 - tol)
        assert nib_hi < sync_lo < sync_hi < pause_lo


# ------------------------------------------------------------ 配置错误 ----

def test_unknown_channel_is_config_error():
    wave = encode_sent(0, 0)
    with pytest.raises(ValueError, match="通道"):
        _run_sent(wave, sent="NOPE")


def test_tolerance_out_of_range_is_config_error():
    wave = encode_sent(0, 0)
    with pytest.raises(ValueError, match="tolerance"):
        SentDecodeNode().run(
            {"in": wave},
            {"sent": "SENT", "tick_s": TICK, "tolerance": 0.5,
             "require_pause": False})


def test_tick_s_must_be_positive():
    wave = encode_sent(0, 0)
    with pytest.raises(ValueError, match="tick_s"):
        SentDecodeNode().run(
            {"in": wave},
            {"sent": "SENT", "tick_s": 0.0, "tolerance": 0.2,
             "require_pause": False})


def test_upper_tolerance_still_roundtrips():
    events = _run_sent(encode_sent(3, 0xABCDEF, pause=True), tolerance=0.33)
    frames = [e for e in events if e.kind == "sent.frame"]
    assert len(frames) == 1 and frames[0].status == 3
    assert frames[0].data == 0xABCDEF and not frames[0].errors


def test_empty_wave_yields_no_events():
    wave = DigitalWave(channels=("SENT",), initial=1, t_start=0.0,
                       edges_t=[], edges_levels=[], t_end=100 * TICK)
    assert _run_sent(wave) == []
