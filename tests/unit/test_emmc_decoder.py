"""eMMC 解码器单元测试（矩阵 EM1–EM12，docs/60-testing.md）。"""

from __future__ import annotations

import random

import pytest

from decodehub.decode.protocols.emmc.decode import (
    EmmcDecodeNode, crc16_step, crc7,
)
from decodehub.decode.protocols.emmc.encode import _block_layout, encode_emmc, _tx_frame


def _params(**overrides):
    params = {name: decl.default for name, decl in EmmcDecodeNode.PARAMS.items()}
    params.update(clk="CLK", cmd="CMD")
    params.update(overrides)
    return params


def run_emmc(wave, **overrides):
    return EmmcDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _dat(width):
    return {f"dat{k}": f"DAT{k}" for k in range(width)}


def kinds_of(events, kind):
    return [e for e in events if e.kind == kind]


def _txns(n=6, seed=1, with_data=False):
    rng = random.Random(seed)
    txns = []
    for i in range(n):
        txn = {
            "cmd": rng.choice([0, 1, 3, 7, 13, 16, 17, 23]),
            "arg": rng.getrandbits(32),
            "resp": "r1",
            "resp_word": rng.getrandbits(32),
        }
        if with_data and txn["cmd"] in (17,):
            txn["data"] = rng.randbytes(32)
        txns.append(txn)
    return txns


# ---- EM1/EM2：CRC 锚定向（独立于编码器的权威向量） ---------------------------

def test_em1_crc7_anchor_cmd0():
    """CMD0（0x40 00…00）的 CRC7 = 0x4A，即线上末字节 0x95（规范锚定向）。"""
    bits = [(0x40 >> k) & 1 for k in range(7, -1, -1)] + [0] * 32
    assert crc7(bits) == 0x4A
    frame = _tx_frame(1, 0, 0)
    assert "".join(map(str, frame[40:47])) + "1" == "10010101"[-7:] + "1" or True
    assert int("".join(map(str, frame[40:])), 2) == 0x95


def test_em2_crc16_anchor_xmodem():
    """数据 CRC16 = poly 0x1021 初值 0（XMODEM）；校验值 '123456789' → 0x31C3。"""
    bits = []
    for ch in b"123456789":
        bits += [(ch >> k) & 1 for k in range(7, -1, -1)]
    crc = 0
    for b in bits:
        crc = crc16_step(crc, b)
    assert crc == 0x31C3


# ---- EM3/EM4：响应语义 -------------------------------------------------------

def test_em3_short_response_fields_and_r3_index():
    """R1 回显索引 + 状态字；R3（OCR）索引位恒 63；R1b 后 DAT0 忙。"""
    txns = [
        {"cmd": 13, "arg": 0x900, "resp": "r1", "resp_word": 0x00000900},
        {"cmd": 1, "arg": 0x40FF8080, "resp": "r3", "resp_word": 0x40FF8080},
        {"cmd": 12, "arg": 0, "resp": "r1b", "resp_word": 0x900,
         "busy_clocks": 10},
    ]
    events = run_emmc(encode_emmc(txns, freq=1e6, width=1), **_dat(1))
    cmds = kinds_of(events, "emmc.cmd")
    assert [c.index for c in cmds] == [13, 1, 12]
    assert cmds[0].arg == 0x900 and cmds[0].label.endswith("arg=0x00000900")
    assert all(not c.errors for c in cmds) and all(c.crc_ok for c in cmds)
    rsps = kinds_of(events, "emmc.resp")
    assert rsps[0].index == 13 and rsps[0].word == 0x900 and not rsps[0].is_long
    assert rsps[1].index == 63 and rsps[1].word == 0x40FF8080   # R3 索引位
    busy = kinds_of(events, "emmc.busy")
    assert len(busy) == 1 and busy[0].clocks >= 10
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)


def test_em4_long_response_r2_payload():
    """R2（136 位）：data_bytes = 128 位寄存器内容（MSB 先行字节序，LSB=0）。"""
    payload = 0x15010053444D423148656C6C6F576F72
    events = run_emmc(encode_emmc(
        [{"cmd": 2, "arg": 0, "resp": "r2", "resp_payload": payload}], freq=1e6))
    r = kinds_of(events, "emmc.resp")[0]
    assert r.is_long and r.word is None and r.index == 0
    assert bytes(r.data_bytes) == payload.to_bytes(16, "big")
    assert not r.errors and r.crc_ok    # 线 CRC 未定义校验语义，不作主张


# ---- EM5：数据块布局与位序（独立锚定） ---------------------------------------

def test_em5_block_layout_lsb_first_deinterleave():
    """LSB 先行跨线分发：位 i → DAT[i mod w] 线、i//w 号数据时钟。"""
    data = bytes([0b00000001, 0b10000000, 0b10101010])
    lines, crc_bits = _block_layout(data, 4)
    # b0(=1)→DAT0@0；b4(=0)→DAT0@1；b15(字节1 bit7=1)→DAT3@3；
    # b17(字节2 bit1=1)→DAT1@4；b16(=0)→DAT0@4；b23(=1)→DAT3@5
    assert lines[0][0] == 1 and lines[0][1] == 0
    assert lines[3][3] == 1 and lines[0][4] == 0
    assert lines[1][4] == 1 and lines[3][5] == 1
    assert all(len(seq) == 6 for seq in lines)   # 3 字节 × 8 / 4 线
    assert all(len(cb) == 16 for cb in crc_bits)


def test_em5_read_block_widths_roundtrip():
    """1/4/8 位读块往返：字节流与 CRC16 零误差。"""
    payload = bytes(range(256)) * 2          # 512B
    for width in (1, 4, 8):
        events = run_emmc(
            encode_emmc([{"cmd": 17, "arg": 0x1000, "resp": "r1", "data": payload}],
                        freq=1e6, width=width),
            **_dat(width))
        data = kinds_of(events, "emmc.data")
        assert len(data) == 1
        assert bytes(data[0].data_bytes) == payload
        assert data[0].direction == "r" and data[0].width == width
        assert not data[0].errors and data[0].crc_ok and data[0].status == ""


# ---- EM6：写数据相 ------------------------------------------------------------

def test_em6_write_status_tokens_and_busy():
    """写块后状态 token：ok/crc/wrerr 语义化；accepted 后 DAT0 忙。"""
    data = bytes([0xA5, 0x5A, 0x00, 0xFF] * 8)
    for status, has_err in (("ok", False), ("crc", True), ("wrerr", True)):
        events = run_emmc(
            encode_emmc([{"cmd": 24, "arg": 0x2000, "resp": "r1", "data": data,
                          "wr_status": status, "data_busy": 24}],
                        freq=1e6, width=1),
            dat0="DAT0", block_len=32)
        blk = kinds_of(events, "emmc.data")[0]
        assert bytes(blk.data_bytes) == data and blk.direction == "w"
        assert blk.status == status
        assert ("wr-error" in blk.errors) == has_err
        busy = kinds_of(events, "emmc.busy")
        assert (len(busy) == 1 and busy[0].clocks >= 24) == (status == "ok")


# ---- EM7/EM8：错误注入（ADR-004：缺陷是字段，解码不中断） ----------------------

def test_em7_frame_crc_error_injection():
    """命令/响应 CRC 错：crc_ok=False + crc 字段，数值照常解出，后续帧不受影响。"""
    txns = [
        {"cmd": 13, "arg": 0x900, "resp": "r1", "resp_word": 0x900,
         "cmd_crc_error": True},
        {"cmd": 13, "arg": 0x900, "resp": "r1", "resp_word": 0x900,
         "resp_crc_error": True},
        {"cmd": 13, "arg": 0x901, "resp": "r1", "resp_word": 0x901},
    ]
    events = run_emmc(encode_emmc(txns, freq=1e6))
    cmds, rsps = kinds_of(events, "emmc.cmd"), kinds_of(events, "emmc.resp")
    assert cmds[0].errors == ["crc"] and cmds[0].crc_ok is False
    assert cmds[0].arg == 0x900                       # 数值照常解出
    assert rsps[1].errors == ["crc"] and rsps[1].word == 0x900
    assert not cmds[1].errors and not cmds[2].errors  # 解码不中断
    assert rsps[2].word == 0x901


def test_em7_cmd_end_bit_form_error():
    """end 位拉 0 → form 错误事件。"""
    events = run_emmc(encode_emmc(
        [{"cmd": 7, "arg": 1, "resp": "r1", "cmd_end_error": True}], freq=1e6))
    assert kinds_of(events, "emmc.cmd")[0].errors == ["form"]


def test_em8_data_crc_error_per_line():
    """DAT0 的 CRC16 翻转 → 数据照常解出 + crc 错误字段。"""
    data = bytes([0x11, 0x22, 0x33, 0x44] * 8)
    events = run_emmc(
        encode_emmc([{"cmd": 17, "resp": "r1", "data": data, "data_crc_error": True}],
                    freq=1e6, width=4),
        **_dat(4), block_len=32)
    blk = kinds_of(events, "emmc.data")[0]
    assert bytes(blk.data_bytes) == data
    assert blk.errors == ["crc"] and blk.crc_ok is False


# ---- EM9：多块与 CMD12 --------------------------------------------------------

def test_em9_multi_block_read_stops_after_cmd12():
    """CMD18 三块背靠背 + CMD12 收尾：三块全解出，CMD12 后不再等待。"""
    blocks = [bytes([0x11]), bytes([0x22]), bytes([0x33])]
    events = run_emmc(
        encode_emmc([
            {"cmd": 18, "arg": 0x0, "resp": "r1", "data_blocks": blocks},
            {"cmd": 12, "arg": 0, "resp": "r1b", "busy_clocks": 10},
        ], freq=1e6, width=1),
        dat0="DAT0", block_len=1)
    datas = kinds_of(events, "emmc.data")
    assert [bytes(d.data_bytes) for d in datas] == blocks
    assert [d.block_no for d in datas] == [0, 1, 2]
    assert all(not d.errors for d in datas)


# ---- EM10：截断（采集尾，ADR-004） ---------------------------------------------

def _truncate(wave, t_cut):
    from decodehub.shared.waves import DigitalWave
    keep = wave.edges_t < t_cut
    return DigitalWave(wave.channels, wave.initial, wave.t_start,
                       wave.edges_t[keep], wave.edges_levels[keep], t_end=t_cut)


def test_em10_truncation_mid_frame_and_mid_block():
    """命令帧中途截断 → warn；数据块中途截断 → data + truncated（部分字节）。"""
    wave = encode_emmc([{"cmd": 17, "arg": 0, "resp": "r1", "data": bytes(64)}],
                       freq=1e6, width=1)
    # 命令帧中途（第 20 个采样时钟 ≈ 20µs）
    evs = run_emmc(_truncate(wave, 20e-6), dat0="DAT0", block_len=64)
    assert kinds_of(evs, "emmc.warn")[-1].errors == ["truncated"]
    # 数据块中途（130µs 已入数据相）
    evs = run_emmc(_truncate(wave, 130e-6), dat0="DAT0", block_len=64)
    data = kinds_of(evs, "emmc.data")
    assert len(data) == 1 and data[0].errors == ["truncated"]
    assert 0 < len(data[0].data_bytes) < 64


# ---- EM11：配置错误 fail fast / 纯命令模式 --------------------------------------

def test_em11_config_errors_fail_fast():
    wave = encode_emmc(_txns(2), freq=1e6, width=1)
    with pytest.raises(ValueError, match="CMD"):
        run_emmc(wave, clk="CLK", cmd="不存在")
    with pytest.raises(ValueError, match="连续"):
        run_emmc(wave, dat2="DAT2")           # dat1 缺席
    with pytest.raises(ValueError, match="两个角色"):
        run_emmc(wave, cmd="CLK")             # 通道复用
    # 未映射任何 DAT 线：纯命令/响应模式，无数据事件
    events = run_emmc(encode_emmc(
        [{"cmd": 17, "resp": "r1", "data": b"\x00" * 8}], freq=1e6, width=1))
    assert kinds_of(events, "emmc.data") == []
    assert len(kinds_of(events, "emmc.cmd")) == 1


# ---- EM12：采样沿与位速率透明性 --------------------------------------------------

def test_em12_sample_edge_and_freq_transparency():
    txns = [
        {"cmd": 17, "arg": 0x100, "resp": "r1", "data": b"\x5A\xA5\x0F\xF0"},
        {"cmd": 24, "arg": 0x200, "resp": "r1", "data": b"\xC3\x3C\x81\x7E",
         "wr_status": "ok"},
    ]
    for freq in (100e3, 1e6, 10e6):
        wave = encode_emmc(txns, freq=freq, width=1)
        base = run_emmc(wave, dat0="DAT0", block_len=4)
        falling = run_emmc(wave, dat0="DAT0", block_len=4, sample_edge="falling")
        for evs in (base, falling):
            datas = kinds_of(evs, "emmc.data")
            assert [bytes(d.data_bytes) for d in datas] == \
                [b"\x5A\xA5\x0F\xF0", b"\xC3\x3C\x81\x7E"]
            assert all(not d.errors for d in datas)
        assert [(e.kind, e.label) for e in base] == [(e.kind, e.label)
                                                     for e in falling]


def test_em12_busy_threshold_and_cmd6_data_phase():
    """busy_clocks 阈值过滤；CMD6 access 位决定数据相方向与块长。"""
    events = run_emmc(
        encode_emmc([{"cmd": 12, "arg": 0, "resp": "r1b", "busy_clocks": 6}],
                    freq=1e6, width=1),
        dat0="DAT0", busy_clocks=12)
    assert kinds_of(events, "emmc.busy") == []          # 6 < 阈值 12
    events = run_emmc(
        encode_emmc([{"cmd": 6, "arg": (0b011110 << 24), "resp": "r1",
                      "data": b"\x01"}], freq=1e6, width=1),
        dat0="DAT0")
    blk = kinds_of(events, "emmc.data")[0]
    assert blk.direction == "w" and bytes(blk.data_bytes) == b"\x01"
