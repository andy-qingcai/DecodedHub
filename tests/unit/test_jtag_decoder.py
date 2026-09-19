"""JTAG 解码器单元测试（矩阵 JT1–JT9，docs/60-testing.md）。

规范锚点：IEEE Std 1149.1 Test Access Port / TAP controller 状态机（TI
"IEEE Std 1149.1 (JTAG) Testability Primer" Figure 3-3 及 §3）：TMS/TDI 在
TCK 上升沿采样、TDO 在下降沿变化；TMS 连续 5 个 TCK 高电平从任意状态进入
Test-Logic-Reset。JT1 的 TMS/TDI/TDO 位序列逐拍手写（独立于 encode.py）。
"""

import pytest

from decodehub.decode.protocols.jtag.decode import JtagDecodeNode
from decodehub.decode.protocols.jtag.encode import encode_jtag
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in JtagDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_jtag(wave, **overrides):
    return JtagDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def resets(events):
    return [e for e in events if e.kind == "jtag.reset"]


def scans(events, reg=None):
    out = [e for e in events if e.kind in ("jtag.ir_scan", "jtag.dr_scan")]
    if reg:
        out = [e for e in out if e.reg == reg]
    return out


def warns(events):
    return [e for e in events if e.kind == "jtag.warn"]


def _wave_from_clocks(clocks, *, freq: float = 1e6,
                      channels=("TCK", "TMS", "TDI", "TDO")) -> DigitalWave:
    """独立于编码器的手工波形：clocks = [(tms, tdi, tdo)] 每拍一个 TCK 周期。"""
    half = 0.5 / freq
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"TCK": 0, "TMS": 1, "TDI": 0, "TDO": 1}
    t = 0.0

    def set_(**kw):
        nonlocal t
        t += half
        cur.update(kw)
        snaps.append((t, dict(cur)))

    for tms, tdi, tdo in clocks:
        set_(TMS=tms, TDI=tdi, TDO=tdo, TCK=0)   # 下降沿：host 驱动 TMS/TDI，target 驱动 TDO
        set_(TCK=1)                              # 上升沿：采样
    segs = [(tt, (st["TCK"] << 0) | (st["TMS"] << 1) | (st["TDI"] << 2) | (st["TDO"] << 3))
            for tt, st in snaps]
    return DigitalWave.from_segments(list(channels), 0b0000, segs, t_end=t)


def _slice_wave(wave: DigitalWave, cut: float) -> DigitalWave:
    """丢弃 cut 之前的边沿，初始快照取 cut 时刻电平（TDO 通道可缺席）。"""
    keep = wave.edges_t > cut
    initial = (wave.level_at("TCK", cut) | (wave.level_at("TMS", cut) << 1)
               | (wave.level_at("TDI", cut) << 2))
    if "TDO" in wave.channels:
        initial |= wave.level_at("TDO", cut) << 3
    return DigitalWave(wave.channels, initial, wave.t_start,
                       wave.edges_t[keep], wave.edges_levels[keep],
                       wave.t_end, wave.sample_rate, wave.n_samples)


def test_jt1_spec_golden_tap_walk_reset_then_ir_scan():
    """手写 TAP 位序列：5×TMS=1 复位 + 4 位 IR 扫描（tdi=0b1010, tdo=0b0011）。

    时序对齐 IEEE 1149.1：装载发生在 Capture-IR 期末沿（进入 Shift 的那个
    上升沿），其后 4 个 Shift 期各移 1 位、末沿 TMS=1 退出。
    """
    clocks = [(1, 0, 1)] * 5          # Test-Logic-Reset
    clocks.append((0, 0, 1))          # TLR → RTI
    clocks += [(1, 0, 1), (1, 0, 1)]  # RTI → SelDR → SelIR
    clocks.append((0, 0, 1))          # SelIR → Capture-IR
    clocks.append((0, 0, 1))          # Capture 期（末沿装载 → Shift）
    # Shift-IR 4 拍：TDI 线序 LSB 先行 0b1010 → 0,1,0,1；TDO 0b0011 → 1,1,0,0
    clocks += [(0, 0, 1), (0, 1, 1), (0, 0, 0), (1, 1, 0)]
    clocks.append((1, 0, 0))          # Exit1 → Update-IR
    clocks.append((0, 0, 0))          # Update → RTI
    clocks += [(0, 0, 1)] * 2         # RTI 空闲
    events = run_jtag(_wave_from_clocks(clocks))
    assert len(resets(events)) == 1
    (ir,) = scans(events, "ir")
    assert (ir.length, ir.tdi) == (4, 0b1010)
    assert ir.tdo == 0b0011 and ir.tdi_bits == [0, 1, 0, 1]
    assert not ir.errors
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)


def test_jt2_pause_resume_merges_scan_and_reset_aborts():
    """Pause→Exit2→Shift 继续移位合并为一次扫描；复位打断的扫描静默丢弃。"""
    ops = [
        {"reset": True},
        {"scan": "dr", "tdi": 0x12, "length": 8, "pause_after": 4, "tdo": 0x34},
        {"reset": True},
        {"scan": "ir", "tdi": 0b10, "length": 2},
    ]
    events = run_jtag(encode_jtag(ops))
    drs = scans(events, "dr")
    assert len(drs) == 1 and drs[0].length == 8 and drs[0].tdi == 0x12
    assert drs[0].tdo == 0x34
    assert len(resets(events)) == 2
    (ir,) = scans(events, "ir")
    assert (ir.length, ir.tdi) == (2, 0b10)
    assert not warns(events)


def test_jt3_scan_roundtrip_matrix():
    """IR/DR × 位长 1..32 × 边界值（0x00/0x1/高位 1/0x5A 位型），无 TDO 通道。"""
    truth = [(reg, n, tdv) for reg in ("ir", "dr") for n, tdv in
             [(1, 0b1), (2, 0b10), (3, 0b101), (4, 0b1010), (7, 0b1010101),
              (8, 0x5A), (16, 0xAA55), (32, 0xDEADBEEF)]]
    ops = [{"scan": reg, "tdi": tdv, "length": n} for reg, n, tdv in truth]
    wave = encode_jtag(ops)
    assert "TDO" not in wave.channels
    got = [(e.reg, e.length, e.tdi) for e in scans(run_jtag(wave))]
    assert got == truth
    assert all(e.tdo is None for e in scans(run_jtag(wave)))
    assert not warns(run_jtag(wave))


def test_jt3_scan_with_tdo_roundtrip():
    ops = [
        {"scan": "ir", "tdi": 0x2, "length": 8, "tdo": 0x81},
        {"scan": "dr", "tdi": 0xDEADBEEF, "length": 32, "tdo": 0xCAFEBABE},
        {"scan": "dr", "tdi": 0, "length": 5, "tdo": 0b10101},
    ]
    events = run_jtag(encode_jtag(ops))
    ir, dr1, dr2 = scans(events)
    assert (ir.reg, ir.length, ir.tdi, ir.tdo) == ("ir", 8, 0x2, 0x81)
    assert (dr1.length, dr1.tdi, dr1.tdo) == (32, 0xDEADBEEF, 0xCAFEBABE)
    assert (dr2.length, dr2.tdi, dr2.tdo) == (5, 0, 0b10101)
    assert dr1.tdo_bits[0] == 0  # 线序首 bit = LSB（0xBABE 末位 0）
    assert not [e for e in events if e.errors]


def test_jt4_resets_interleaved_are_recoverable():
    ops = []
    for k in range(3):
        ops += [{"scan": "dr", "tdi": 0x11 * (k + 1), "length": 8}, {"reset": True}]
    events = run_jtag(encode_jtag(ops))
    assert len(resets(events)) == 3
    drs = scans(events, "dr")
    assert [d.tdi for d in drs] == [0x11, 0x22, 0x33]
    assert all(not e.errors for e in events)


def test_jt5_optional_tdo_channel_absent():
    ops = [{"scan": "ir", "tdi": 0b1101, "length": 4},
           {"scan": "dr", "tdi": 0x3C, "length": 8}]
    wave = encode_jtag(ops)
    assert "TDO" not in wave.channels
    events = run_jtag(wave)
    ir, dr = scans(events)
    assert (ir.tdi, ir.tdo, ir.tdo_bits) == (0b1101, None, None)
    assert (dr.length, dr.tdi) == (8, 0x3C)


def test_jt6_truncated_shift_reports_warn():
    ops = [{"reset": True}, {"scan": "dr", "tdi": 0xFF, "length": 8},
           {"scan": "dr", "tdi": 0x5A, "length": 8}]
    wave = encode_jtag(ops)
    half = 0.5 / 1e6
    keep = wave.edges_t <= wave.t_end - 6 * 2 * half   # 最后一次扫描移位中途截断
    tail = DigitalWave(wave.channels, wave.initial, wave.t_start,
                       wave.edges_t[keep], wave.edges_levels[keep],
                       float(wave.edges_t[keep][-1]), wave.sample_rate,
                       wave.n_samples)
    events = run_jtag(tail)
    wn = warns(events)
    assert len(wn) == 1 and wn[0].errors == ["truncated"]
    assert len(scans(events, "dr")) == 1   # 前序完整扫描不受影响


def test_jt7_mid_capture_start_recovers_after_reset():
    """采集自扫描中段开始：首个扫描降级诚实呈现；复位后帧序完全恢复。"""
    ops = [{"scan": "dr", "tdi": 0x87, "length": 8},
           {"reset": True},
           {"scan": "dr", "tdi": 0x3C, "length": 8}]
    wave = encode_jtag(ops)
    clk_t, clk_lv = wave.edge_stream("TCK")
    cut = float(clk_t[clk_lv == 1][10])   # 落在首个扫描内部
    tail = _slice_wave(wave, cut)
    events = run_jtag(tail)
    assert len(resets(events)) == 1
    (dr,) = scans(events, "dr")
    assert (dr.length, dr.tdi) == (8, 0x3C)
    assert not dr.errors


def test_jt8_zero_length_scan_and_back_to_back():
    """零位移扫描（Capture→Exit1）照常成事件；背靠背扫描零空闲。"""
    ops = [{"scan": "ir", "tdi": 0, "length": 0},
           {"scan": "dr", "tdi": 0xA, "length": 4},
           {"scan": "dr", "tdi": 0x5, "length": 4}]
    events = run_jtag(encode_jtag(ops))
    ir, dr1, dr2 = scans(events)
    assert (ir.reg, ir.length) == ("ir", 0)
    assert (dr1.tdi, dr2.tdi) == (0xA, 0x5)
    assert not warns(events)


def test_jt9_channel_config_errors_fail_fast():
    ops = [{"scan": "dr", "tdi": 0, "length": 4}]
    wave = encode_jtag(ops)
    with pytest.raises(ValueError, match="不存在"):
        run_jtag(wave, tms="NOPE")
    with pytest.raises(ValueError, match="同一通道"):
        run_jtag(wave, tdi="TMS")
    with pytest.raises(ValueError, match="同一通道"):
        run_jtag(wave, tdo="TCK")
    three = DigitalWave.from_segments(("TCK", "TMS", "TDI"), 0b000, [], t_end=1e-6)
    events = run_jtag(three)   # 缺 TDO 可用（可选角色）→ 空流零事件
    assert events == []


def test_jt9_tdo_channel_equal_to_required_channel_is_rejected():
    ops = [{"scan": "dr", "tdi": 0, "length": 4}]
    wave = encode_jtag(ops)
    with pytest.raises(ValueError, match="同一通道"):
        run_jtag(wave, tdo="TDI")
