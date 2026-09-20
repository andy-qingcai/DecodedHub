"""SWD 两线调试口被动解码器回归（矩阵 W1–W7，docs/60-testing.md）。"""

import pytest

from decodehub.decode.protocols.swd.decode import SwdDecodeNode
from decodehub.decode.protocols.swd.encode import encode_swd
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in SwdDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_swd(wave, **overrides):
    return SwdDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def transfers(events):
    return [e for e in events if e.kind == "swd.transfer"]


def test_w1_read_write_fields_and_data():
    wave = encode_swd([
        {"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0x1F2E3D4C},
        {"apndp": 1, "rnw": 0, "addr": 0x4, "ack": "ok", "data": 0xDEADBEEF},
    ])
    trs = transfers(run_swd(wave))
    assert len(trs) == 2
    rd, wr = trs
    assert (rd.apndp, rd.rnw, rd.addr, rd.ack) == (0, 1, 0x0, "ok")
    assert rd.data == 0x1F2E3D4C and not rd.errors
    assert (wr.apndp, wr.rnw, wr.addr, wr.ack) == (1, 0, 0x4, "ok")
    assert wr.data == 0xDEADBEEF and not wr.errors


def test_w1_back_to_back_packets_without_idle():
    pkts = [{"apndp": 0, "rnw": 0, "addr": 0x8, "ack": "ok", "data": v}
            for v in (0x00, 0xFFFFFFFF, 0xA5A5A5A5)]
    wave = encode_swd(pkts, idle_clocks=0)
    trs = transfers(run_swd(wave))
    assert [t.data for t in trs] == [0x00, 0xFFFFFFFF, 0xA5A5A5A5]
    assert all(not t.errors for t in trs)


def test_w2_wait_and_fault_are_events_not_exceptions():
    wave = encode_swd([
        {"apndp": 1, "rnw": 1, "addr": 0xC, "ack": "wait"},
        {"apndp": 0, "rnw": 0, "addr": 0x0, "ack": "fault"},
        {"apndp": 0, "rnw": 1, "addr": 0x4, "ack": "ok", "data": 7},
    ])
    trs = transfers(run_swd(wave))
    assert [t.ack for t in trs] == ["wait", "fault", "ok"]
    assert trs[0].errors == ["wait"] and trs[0].data is None
    assert trs[1].errors == ["fault"] and trs[1].data is None
    assert not trs[2].errors and trs[2].data == 7  # 错误不中断后续包


def test_w2_invalid_ack_pattern_is_reported():
    wave = encode_swd([{"apndp": 0, "rnw": 1, "addr": 0x0, "ack": 0b000}])
    trs = transfers(run_swd(wave))
    assert trs[0].ack == "bad" and trs[0].errors == ["ack-invalid"]
    assert trs[0].data is None


def test_w3_line_reset_event_and_recovery():
    wave = encode_swd([
        {"reset": 64, "apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0x11223344},
    ])
    events = run_swd(wave)
    resets = [e for e in events if e.kind == "swd.reset"]
    assert len(resets) == 1 and resets[0].clocks >= 50
    (tr,) = transfers(events)
    assert tr.data == 0x11223344 and not tr.errors  # 复位后正常解包


def test_w3_all_ones_traffic_does_not_trigger_reset():
    pkts = [{"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0xFFFFFFFF}
            for _ in range(4)]
    events = run_swd(encode_swd(pkts, idle_clocks=0))
    assert not [e for e in events if e.kind == "swd.reset"]


def test_w4_request_parity_error_injection():
    wave = encode_swd([
        {"apndp": 1, "rnw": 0, "addr": 0x4, "ack": "ok", "data": 0x0F0F0F0F,
         "req_parity_error": True},
        {"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 5},
    ])
    trs = transfers(run_swd(wave))
    assert "req-parity" in trs[0].errors
    assert (trs[0].apndp, trs[0].rnw, trs[0].addr) == (1, 0, 0x4)
    assert not trs[1].errors  # 解码不中断，恢复点 = 下一包起始位


def test_w4_data_parity_error_injection():
    wave = encode_swd([
        {"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0x12345678,
         "data_parity_error": True},
    ])
    (tr,) = transfers(run_swd(wave))
    assert tr.errors == ["data-parity"] and tr.data == 0x12345678


def test_w4_write_data_parity_error_injection():
    wave = encode_swd([
        {"apndp": 1, "rnw": 0, "addr": 0x8, "ack": "ok", "data": 0xFFFFFFFF,
         "data_parity_error": True},
    ])
    (tr,) = transfers(run_swd(wave))
    assert tr.errors == ["data-parity"] and tr.data == 0xFFFFFFFF


def test_w5_truncated_capture_mid_data_reports_event():
    wave = encode_swd([{"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0x55AA}])
    bit_t = 1e-6
    cut_t = wave.t_end - 10 * bit_t  # 数据相中途截断
    m = wave.edges_t < cut_t
    cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                      t_start=wave.t_start, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=cut_t)
    events = run_swd(cut)
    (tr,) = transfers(events)
    assert tr.errors == ["truncated"] and tr.data is None and tr.ack == "ok"


def test_w5_bad_request_framing_warns_then_resyncs():
    # 8 个伪时钟（stop 位=1，请求帧不合法）+ 一个合法包（avsbus 重同步测试同款拼装法）
    valid = encode_swd([{"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 0x42}])
    bit_t = 1e-6
    bad_bits = (1, 0, 1, 0, 1, 0, 1, 1)  # start=1 … stop=1 ← 非法
    segs: list[tuple[float, int]] = []
    t = 4 * bit_t
    for b in bad_bits:
        t += bit_t / 2
        segs.append((t, b << 1))          # SWCLK 下降沿：驱动本位（DIO=bit1）
        t += bit_t / 2
        segs.append((t, (b << 1) | 1))    # SWCLK 上升沿（采样点）
    shift = t + bit_t
    segs.extend((shift + float(et), int(el))
                for et, el in zip(valid.edges_t, valid.edges_levels))
    combined = DigitalWave.from_segments(
        list(valid.channels), 0b00, segs, t_end=shift + valid.t_end,
        sample_rate=valid.sample_rate, n_samples=valid.n_samples)
    events = run_swd(combined)
    warns = [e for e in events if e.kind == "swd.warn"]
    assert len(warns) == 1 and warns[0].errors == ["req-framing"]
    (tr,) = transfers(events)
    assert tr.data == 0x42 and not tr.errors  # 重同步后正常解包


def test_w11_jtag_to_swd_sequence_recognized_without_framing_warns():
    # spec 序列：≥50 时钟高（TAP 复位）+ 16 位魔数 0xE79E（MSB 先行）
    wave = encode_swd([
        {"jtag_to_swd": 51, "apndp": 0, "rnw": 1, "addr": 0x0,
         "ack": "ok", "data": 0x01020304},
    ])
    events = run_swd(wave)
    kinds = [e.kind for e in events]
    assert "swd.jtag_to_swd" in kinds
    assert "swd.reset" in kinds          # TAP 复位高游程本身 ≥50 时钟，照常报告
    assert not [e for e in events if e.errors == ["req-framing"]]  # 不再误报
    (seq,) = [e for e in events if e.kind == "swd.jtag_to_swd"]
    assert seq.t_end > seq.t_start and not seq.errors
    (tr,) = transfers(events)
    assert tr.data == 0x01020304 and not tr.errors  # 序列后的包正常解码
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)


def test_w11_magic_with_tap_padding_before_sequence():
    # TAP 复位拖长到 60 时钟（魔数前有填充高位）仍可识别
    wave = encode_swd([
        {"jtag_to_swd": 60, "apndp": 1, "rnw": 0, "addr": 0x4,
         "ack": "ok", "data": 0xA},
    ])
    events = run_swd(wave)
    assert len([e for e in events if e.kind == "swd.jtag_to_swd"]) == 1
    assert not [e for e in events if e.errors == ["req-framing"]]
    (tr,) = transfers(events)
    assert tr.data == 0xA and not tr.errors


def test_w11_bare_magic_without_leading_high_run_stays_a_warning():
    # spec 要求魔数前有 ≥50 时钟高游程；裸魔数按未知位流告警，不发序列事件
    wave = encode_swd([
        {"jtag_to_swd": 0, "apndp": 0, "rnw": 1, "addr": 0x0,
         "ack": "ok", "data": 1},
    ])
    events = run_swd(wave)
    assert not [e for e in events if e.kind == "swd.jtag_to_swd"]
    assert [e for e in events if e.errors == ["req-framing"]]


def test_w6_falling_edge_sampling():
    wave = encode_swd([
        {"apndp": 1, "rnw": 1, "addr": 0x4, "ack": "ok", "data": 0x0F1E2D3C},
    ])
    rising = transfers(run_swd(wave))[0]
    falling = transfers(run_swd(wave, sample_edge="falling"))[0]
    assert falling.data == rising.data == 0x0F1E2D3C
    assert not falling.errors


def test_w7_channel_configuration_errors_raise():
    wave = encode_swd([{"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 1}])
    with pytest.raises(ValueError, match="不存在"):
        run_swd(wave, clk="NOPE")
    with pytest.raises(ValueError, match="SWDIO"):
        single = wave.select(["SWCLK"])
        run_swd(single)


def test_events_globally_time_ordered():
    wave = encode_swd([
        {"reset": 60, "apndp": 0, "rnw": 1, "addr": 0x0, "ack": "ok", "data": 1},
        {"apndp": 1, "rnw": 0, "addr": 0x4, "ack": "wait"},
        {"reset": 55, "apndp": 0, "rnw": 1, "addr": 0x8, "ack": "ok", "data": 2},
    ])
    events = run_swd(wave)
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)
    assert [e.to_dict()["kind"] for e in events]  # to_dict 过 schema 校验
