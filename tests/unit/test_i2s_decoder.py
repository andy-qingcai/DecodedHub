"""I2S 被动解码器回归（矩阵 IS1–IS8，docs/60-testing.md）。"""

import pytest

from decodehub.decode.protocols.i2s.decode import I2sDecodeNode
from decodehub.decode.protocols.i2s.encode import encode_i2s
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in I2sDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_i2s(wave, **overrides):
    return I2sDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def words(events):
    return [e for e in events if e.kind == "i2s.word"]


def test_is1_standard_format_stereo_roundtrip():
    """IS1：标准 I2S（WS 领先 MSB 一拍）——16 位词 × 32 位槽（最常见配置），
    L/R 交替往返。"""
    pairs = [(0x1234, 0x5678), (0x9ABC, 0xDEF0), (0x0001, 0x8000)]
    wave = encode_i2s([v for p in pairs for v in p], sck_hz=1e6,
                      word_bits=16, slot_bits=32, format="i2s")
    ws = words(run_i2s(wave, format="i2s", word_bits=16))
    assert [(w.left, w.value) for w in ws] == \
        [(i % 2 == 0, v) for i, v in enumerate(v for p in pairs for v in p)]
    assert all(w.word_bits == 16 and w.slot_bits == 32 for w in ws)
    assert all(not e.errors for e in run_i2s(wave))


def test_is2_slot_wider_than_word():
    """IS2：槽宽 24 / 词 16（标准格式延迟位 + 槽尾填充）——取延迟后前 16 位。"""
    data = [0x1234, 0xABCD, 0x0000, 0xFFFF]
    wave = encode_i2s(data, sck_hz=1e6, word_bits=16, slot_bits=24, format="i2s")
    ws = words(run_i2s(wave, format="i2s", word_bits=16))
    assert [(w.left, w.value) for w in ws] == \
        [(True, 0x1234), (False, 0xABCD), (True, 0x0000), (False, 0xFFFF)]
    assert all(w.slot_bits == 24 for w in ws)


def test_is3_left_and_right_justified_variants():
    """IS3：LJ（无延迟、MSB 对 WS 沿）与 RJ（LSB 对槽末）变体往返。"""
    data = [0x1AB, 0x0CD, 0x123, 0x045]
    for fmt in ("lj", "rj"):
        wave = encode_i2s(data, sck_hz=1e6, word_bits=12, slot_bits=16, format=fmt)
        ws = words(run_i2s(wave, format=fmt, word_bits=12))
        assert [(w.left, w.value) for w in ws] == \
            [(True, 0x1AB), (False, 0x0CD), (True, 0x123), (False, 0x045)]


def test_is4_word_bits_auto_from_slot_width():
    """IS4：word_bits=0（自动）——i2s 取槽宽-1，lj 取全槽。"""
    wave = encode_i2s([0x2AD5, 0x552A], sck_hz=1e6, word_bits=15,
                      slot_bits=16, format="i2s")
    ws = words(run_i2s(wave, format="i2s", word_bits=0))
    assert [w.value for w in ws] == [0x2AD5, 0x552A]
    assert all(w.word_bits == 15 for w in ws)
    wave_lj = encode_i2s([0x55AA, 0xAA55], sck_hz=1e6, word_bits=16,
                         slot_bits=16, format="lj")
    ws_lj = words(run_i2s(wave_lj, format="lj", word_bits=0))
    assert [w.value for w in ws_lj] == [0x55AA, 0xAA55]
    assert all(w.word_bits == 16 for w in ws_lj)


def test_is5_handcrafted_three_wire_wave_anchors_layout():
    """IS5：独立锚点（不依赖 encode_i2s）：手工逐沿构造三通道波形——
    WS 翻转领先 MSB 一个 SCK 周期（标准格式）、SD 于下降沿切换、上升沿
    采样、WS=0 左声道，逐位核对延迟语义与声道归属。"""
    values = [0x6DB, 0x249]                        # 交错 01 图案，12 位词
    slot_bits, word_bits, half = 16, 12, 0.5e-6    # 16 位槽 @1MHz
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"SCK": 0, "WS": 1, "SD": 0}
    t = 2e-6

    def set_(dt, **kw):
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))

    for wi, v in enumerate(values):                # 槽 0=左（WS 翻成 0）、槽 1=右
        set_(half, WS=wi % 2)                      # WS 沿领先首拍半个周期
        for k in range(slot_bits):
            bit = (v >> (word_bits - 1 - (k - 1))) & 1 if 1 <= k <= word_bits else 0
            set_(half, SCK=0, SD=bit)              # 下降沿：SD 切换
            set_(half, SCK=1)                      # 上升沿：采样
    segs, state = [], 0b100                        # 起始 WS=1：首槽 WS 1→0 沿真实存在
    for tt, st in snaps:
        mask = (st["SCK"] << 0) | (st["WS"] << 1) | (st["SD"] << 2)
        if mask != state:
            state = mask
            segs.append((tt, mask))
    t += half                               # 尾部留半周期：末上升沿严格早于 t_end
    wave = DigitalWave.from_segments(("SCK", "WS", "SD"), 0b100, segs, t_end=t)
    ws = words(run_i2s(wave, format="i2s", word_bits=12))
    assert [(w.left, w.value) for w in ws] == \
        [(True, 0x6DB), (False, 0x249)]
    assert all(w.slot_bits == 16 and not w.errors for w in ws)


def test_is6_ws_polarity_variant():
    """IS6：WS 极性反相变体全往返（部分 LJ/RJ 器件惯例，编码/解码两侧同用
    反相参数）——声道归属照常正确且无告警；同一波形按缺省极性解读则声道
    互换（参数语义双向核对）。"""
    data = [0x0F0, 0x171]
    wave = encode_i2s(data, sck_hz=1e6, word_bits=12, slot_bits=16, format="lj",
                      ws_low_left=False)
    evs = run_i2s(wave, format="lj", word_bits=12, ws_low_left=False)
    ws = words(evs)
    assert [(w.left, w.value) for w in ws] == \
        [(True, 0x0F0), (False, 0x171)]
    assert all(e.kind != "i2s.warn" for e in evs)
    ws_def = words(run_i2s(wave, format="lj", word_bits=12))   # 缺省极性：声道互换
    assert [(w.left, w.value) for w in ws_def] == \
        [(False, 0x0F0), (True, 0x171)]


def test_is7_word_overflow_flags_form_and_stall_warns():
    """IS7：word_bits 超槽可用位 → form 标注（可用位照常解出，MSB 对齐）；
    SCK 停振的空槽（两次 WS 翻转间无时钟沿）→ sck-stall 告警；
    编码器契约：i2s 格式槽宽须 ≥ 词宽+1。"""
    wave = encode_i2s([0x1234, 0x5678], sck_hz=1e6, word_bits=16,
                      slot_bits=24, format="i2s")
    ws = words(run_i2s(wave, format="i2s", word_bits=25))   # 25 > 24-1
    assert all("form" in w.errors for w in ws)
    # 23 个可用数据位：16 位词 MSB 对齐 + 7 个零填充
    assert [w.value for w in ws] == [0x1234 << 7, 0x5678 << 7]
    with pytest.raises(ValueError, match="槽"):
        encode_i2s([0x1234], word_bits=16, slot_bits=16, format="i2s")

    # 空槽：正常槽（16 拍）后 WS 立即再次翻转，中间无 SCK 沿
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"SCK": 0, "WS": 0, "SD": 0}
    t = 2e-6
    for k in range(16):
        cur = {**cur, "SCK": 0, "SD": 0}
        t += 0.5e-6
        snaps.append((t, dict(cur)))
        cur = {**cur, "SCK": 1}
        t += 0.5e-6
        snaps.append((t, dict(cur)))
    t += 0.5e-6
    snaps.append((t, {**cur, "WS": 1}))            # WS 翻转（无 SCK 沿跟随）
    t += 1e-6
    snaps.append((t, {**cur, "WS": 0}))            # 空槽结束
    segs3, state3 = [], 0
    for tt, st in snaps:
        mask = (st["SCK"] << 0) | (st["WS"] << 1) | (st["SD"] << 2)
        if mask != state3:
            state3 = mask
            segs3.append((tt, mask))
    wave3 = DigitalWave.from_segments(("SCK", "WS", "SD"), 0, segs3, t_end=t)
    evs3 = run_i2s(wave3, format="i2s", word_bits=0)
    warns = [e for e in evs3 if e.kind == "i2s.warn"]
    assert len(warns) == 1 and "sck-stall" in warns[0].errors   # 恰一条：仅真实空槽


def test_is8_capture_tail_partial_slot_still_decodes():
    """IS8：采集尾截去槽尾（音频流常态）——完整槽照常解出，不标错误。"""
    wave = encode_i2s([0x1234, 0x5678, 0x9ABC], sck_hz=1e6,
                      word_bits=16, slot_bits=32, format="i2s")
    cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                      t_start=wave.t_start, edges_t=wave.edges_t[:-6],
                      edges_levels=wave.edges_levels[:-6], t_end=wave.t_end - 1e-6)
    ws = words(run_i2s(cut, format="i2s", word_bits=16))
    # 尾槽余 29/32 个沿，16 个数据位仍完整在槽内 → 第 3 词照常零误差解出
    assert [w.value for w in ws] == [0x1234, 0x5678, 0x9ABC]
    assert ws[2].slot_bits == 29
    assert not [e for e in run_i2s(cut) if e.errors]
