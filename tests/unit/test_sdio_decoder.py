"""SDIO 解码器单元测试（矩阵 SD1–SD9，docs/60-testing.md）。

规范锚点：SD Part 1 Physical Layer Simplified Specification Ver 9.10 §4.5/§4.7/§4.9
与 SDIO Part E1 Simplified Specification Ver 3.00 §3.3/§5。SD1/SD2 的位串逐字
取自规范 §4.5 示例（独立于 encode.py 的手工波形，仿 can 的 CA10 先例）。
"""

import numpy as np
import pytest

from decodehub.decode.protocols.sdio.decode import SdioDecodeNode, crc7
from decodehub.decode.protocols.sdio.encode import encode_sdio
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in SdioDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_sdio(wave, **overrides):
    return SdioDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def commands(events):
    return [e for e in events if e.kind == "sdio.command"]


def responses(events):
    return [e for e in events if e.kind == "sdio.response"]


def _wave_from_bitstring(cmd_bits: str, *, freq: float = 1e6) -> DigitalWave:
    """独立于编码器的手工波形：CMD 位串 MSB 先行，每 bit 一个时钟。"""
    half = 0.5 / freq
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"CLK": 0, "CMD": 0}
    t = 0.0

    def set_(**kw):
        nonlocal t
        t += half
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(bit):
        set_(CMD=bit, CLK=0)   # 发送方下降沿驱动
        set_(CLK=1)            # 接收方上升沿采样

    for _ in range(4):
        clock(1)
    for c in cmd_bits:
        clock(int(c))
    for _ in range(2):
        clock(1)
    segs = [(tt, (st["CLK"] << 0) | (st["CMD"] << 1)) for tt, st in snaps]
    return DigitalWave.from_segments(("SDCLK", "SDCMD"), 0b00, segs, t_end=t)


def _truncate(wave: DigitalWave, t_end: float) -> DigitalWave:
    keep = wave.edges_t <= t_end
    return DigitalWave(wave.channels, wave.initial, wave.t_start,
                       wave.edges_t[keep], wave.edges_levels[keep], t_end,
                       wave.sample_rate, wave.n_samples)


# ---------------------------------------------------------------- SD1/SD2 ---

def test_sd1_spec_golden_crc7_vectors():
    """Part1 §4.5 CRC7 示例：G(x)=x^7+x^3+1，保护 40 位。

    第三例的规范印刷串 status 含一个多余前导 0（33 位）；正确 32 位
    status = 0x00000900（state=tran + ready），CRC 与规范一致。
    """
    assert crc7(int("01" + "000000" + "0" * 32, 2), 40) == 0b1001010
    assert crc7(int("01" + "010001" + "0" * 32, 2), 40) == 0b0101010
    assert crc7(int("00" + "010001" + f"{0x00000900:032b}", 2), 40) == 0b0110011


def test_sd2_spec_golden_full_frames_decode():
    """§4.5 示例整帧（手工波形，不经过 encode.py）：CMD0/CMD17/R1 三帧。"""
    cmd0 = "01" + "000000" + "0" * 32 + "1001010" + "1"
    cmd17 = "01" + "010001" + "0" * 32 + "0101010" + "1"
    r17 = "00" + "010001" + f"{0x00000900:032b}" + "0110011" + "1"
    events = run_sdio(_wave_from_bitstring(cmd0 + cmd17 + r17))
    cmds = commands(events)
    assert [(c.index, c.arg, c.crc_ok) for c in cmds] == [(0, 0, True), (17, 0, True)]
    assert all(not c.errors for c in cmds)
    (r,) = responses(events)
    assert (r.rtype, r.index, r.arg, r.crc_ok) == ("r1", 17, 0x00000900, True)
    assert not r.errors
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)


# -------------------------------------------------------------------- SD3 ---

def test_sd3_command_matrix_roundtrip():
    idxs = [0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 12, 16, 17, 18, 24, 41, 52, 53, 55, 63]
    args = [0x00000000, 0xFFFFFFFF, 0xA5A5A5A5, 0x87F80000]
    frames = [{"dir": "cmd", "index": i, "arg": args[k % 4] ^ i}
              for k, i in enumerate(idxs)]
    cmds = commands(run_sdio(encode_sdio(frames, freq=1e6, ncr_clocks=4)))
    assert [(c.index, c.arg) for c in cmds] == [(f["index"], f["arg"]) for f in frames]
    assert all(c.crc_ok and not c.errors for c in cmds)


# -------------------------------------------------------------------- SD4 ---

def test_sd4_response_type_classification_by_command_context():
    """R1/R3/R4/R5/R6/R7 按前导命令分类（R3/R4 线上索引恒 63，只能靠上下文）。"""
    frames = [
        {"dir": "cmd", "index": 5, "arg": 0x00FF8000},
        {"dir": "resp", "rtype": "r4", "arg": 0xC5FF8000},   # ready=1 nio=2 mem=1 s18a=1
        {"dir": "cmd", "index": 3, "arg": 0},
        {"dir": "resp", "rtype": "r6", "index": 3, "arg": (0x1234 << 16) | 0x0900},
        {"dir": "cmd", "index": 8, "arg": 0x1AA},
        {"dir": "resp", "rtype": "r7", "index": 8, "arg": 0x1AA},
        {"dir": "cmd", "index": 55, "arg": 0},
        {"dir": "cmd", "index": 41, "arg": 0x40FF8000},
        {"dir": "resp", "rtype": "r3", "arg": 0x80FF8000},
        {"dir": "cmd", "index": 52, "arg": 0x87F80000},
        {"dir": "resp", "rtype": "r5", "index": 52, "arg": (0x08 << 8) | 0xC3},
        {"dir": "cmd", "index": 7, "arg": 0x12340000},
        {"dir": "resp", "rtype": "r1", "index": 7, "arg": 0x0900},
    ]
    events = run_sdio(encode_sdio(frames, freq=1e6))
    resps = responses(events)
    assert [r.rtype for r in resps] == ["r4", "r6", "r7", "r3", "r5", "r1"]
    assert resps[1].rca == 0x1234 and resps[1].index == 3
    assert resps[4].flags == 0x08
    assert resps[0].crc_ok is None and resps[3].crc_ok is None   # R3/R4 无 CRC 保护
    assert all(r.crc_ok for r in (resps[1], resps[2], resps[4], resps[5]))
    assert all(not e.errors for e in events)
    # 标签含语义字段（呈现层只依赖 label 的可读性下限）
    assert "RCA=0x1234" in resps[1].label
    assert "flags=0x08" in resps[4].label


def test_sd4_context_free_response_falls_back_to_shape():
    """无前导命令（采集自响应中段开始）：48 位响应按形态降级为 r1/r3。"""
    cmd7 = "01" + "000111" + f"{0x12340000:032b}"
    arg = 0x00000900
    # 手工构造一条 r1（索引 7 回显）：CRC7 按规范算法
    prot = (7 << 40) | (arg << 8)
    r1 = prot | (crc7(prot >> 8, 40) << 1) | 1
    prot63 = (0x3F << 40) | (arg << 8)           # 索引 63：R3/R4 形态
    r3 = prot63 | (0x7F << 1) | 1                # CRC 位保留 111111
    events = run_sdio(_wave_from_bitstring(f"{r1:048b}{r3:048b}"))
    resps = responses(events)
    assert [r.rtype for r in resps] == ["r1", "r3"]
    assert resps[1].index == 63 and resps[1].crc_ok is None
    assert resps[0].crc_ok is True


# -------------------------------------------------------------------- SD5 ---

def test_sd5_r2_payload_roundtrip_and_crc_error():
    payload = 0xA5B6C7D8E9FA0B1C2D3E4F5A6B7C8D      # 120 位 CID/CSD 内容
    payload_hi = 0xFFFFFFFFFFFFFFFFFFFFFFFF         # 96 位全 1 边界
    frames = [
        {"dir": "cmd", "index": 2, "arg": 0},
        {"dir": "resp", "rtype": "r2", "payload": payload},
        {"dir": "cmd", "index": 9, "arg": 0},
        {"dir": "resp", "rtype": "r2", "payload": 0, "crc_error": True},
        {"dir": "cmd", "index": 10, "arg": 0},
        {"dir": "resp", "rtype": "r2", "payload": payload_hi},
    ]
    events = run_sdio(encode_sdio(frames, freq=1e6))
    resps = responses(events)
    assert [r.payload for r in resps] == [payload, 0, payload_hi]
    assert [r.crc_ok for r in resps] == [True, False, True]
    assert resps[0].errors == [] and resps[1].errors == ["crc"]
    assert all(c.index == 2 or c.index in (9, 10) for c in commands(events))


# -------------------------------------------------------------------- SD6 ---

def test_sd6_crc_error_injection_on_command_and_response():
    frames = [
        {"dir": "cmd", "index": 52, "arg": 0x87F80000, "crc_error": True},
        {"dir": "resp", "rtype": "r5", "index": 52, "arg": 0x0AC3},
        {"dir": "cmd", "index": 53, "arg": 0x88000200},
        {"dir": "resp", "rtype": "r5", "index": 53, "arg": 0x0A01, "crc_error": True},
    ]
    events = run_sdio(encode_sdio(frames, freq=1e6))
    cmds, resps = commands(events), responses(events)
    assert cmds[0].crc_ok is False and cmds[0].errors == ["crc"]
    assert cmds[0].arg == 0x87F80000                      # 数值照常解出（ADR-004）
    assert resps[0].crc_ok is True                        # 解码不中断
    assert resps[1].crc_ok is False and resps[1].errors == ["crc"]
    assert resps[1].flags == 0x0A


# -------------------------------------------------------------------- SD7 ---

def test_sd7_r3_r4_crc_position_reserved_is_honest():
    """R3/R4 的 [7:1] 为保留位而非 CRC：crc_ok=None 且不产生 crc 错误。"""
    frames = [
        {"dir": "cmd", "index": 41, "arg": 0x40FF8000},
        {"dir": "resp", "rtype": "r3", "arg": 0x80FF8000},
        {"dir": "cmd", "index": 5, "arg": 0x00FF8000},
        {"dir": "resp", "rtype": "r4", "arg": 0xC5FF8000},
    ]
    events = run_sdio(encode_sdio(frames, freq=1e6))
    resps = responses(events)
    assert [r.crc_ok for r in resps] == [None, None]
    assert all(not e.errors for e in events)


# -------------------------------------------------------------------- SD8 ---

def test_sd8_truncated_frame_reports_and_resyncs():
    frames = [
        {"dir": "cmd", "index": 17, "arg": 0x10000000},
        {"dir": "resp", "rtype": "r1", "index": 17, "arg": 0x0900},
        {"dir": "cmd", "index": 17, "arg": 0x20000000},
        {"dir": "resp", "rtype": "r1", "index": 17, "arg": 0x0900},
    ]
    wave = encode_sdio(frames, freq=1e6, lead_clocks=8)
    # 命令 1（帧长 48）之后、响应之前截断：从尾部回退 10 个时钟
    half = 0.5 / 1e6
    events = run_sdio(_truncate(wave, wave.t_end - 10 * 2 * half))
    warns = [e for e in events if e.kind == "sdio.warn"]
    assert any("truncated" in e.errors for e in warns)
    assert len(commands(events)) == 2   # 前序完整命令不受影响


def test_sd8_mid_capture_start_garbage_then_resync():
    """帧中段起采：垃圾段诚实标注（crc/framing），后续帧干净恢复。"""
    frames = [
        {"dir": "cmd", "index": 52, "arg": 0x87F80000},
        {"dir": "resp", "rtype": "r5", "index": 52, "arg": 0x0AC3},
        {"dir": "cmd", "index": 52, "arg": 0x88000000},
        {"dir": "resp", "rtype": "r5", "index": 52, "arg": 0x0A42},
    ]
    wave = encode_sdio(frames, freq=1e6)
    # 丢掉前 30 个采样时钟：起点落在命令 0（帧长 48）内部 → 帧中段起采
    clk_t, clk_lv = wave.edge_stream("SDCLK")
    cut = float(clk_t[clk_lv == 1][30])
    keep = wave.edges_t > cut
    tail = DigitalWave(wave.channels, int(wave.level_at("SDCLK", cut))
                       | (wave.level_at("SDCMD", cut) << 1),
                       wave.t_start, wave.edges_t[keep], wave.edges_levels[keep],
                       wave.t_end, wave.sample_rate, wave.n_samples)
    events = run_sdio(tail)
    bad = [e for e in events if e.errors]
    assert any("crc" in e.errors or "framing" in e.errors for e in bad)
    cmds = commands(events)
    assert (cmds[-1].index, cmds[-1].arg, cmds[-1].crc_ok) == (52, 0x88000000, True)
    assert not cmds[-1].errors


# -------------------------------------------------------------------- SD9 ---

def test_sd9_falling_edge_equivalent():
    frames = [
        {"dir": "cmd", "index": 53, "arg": 0x88000200},
        {"dir": "resp", "rtype": "r5", "index": 53, "arg": 0x0A01},
    ]
    wave = encode_sdio(frames, freq=1e6)
    rise = run_sdio(wave, sample_edge="rising")
    fall = run_sdio(wave, sample_edge="falling")
    assert [(e.kind, e.label) for e in rise] == [(e.kind, e.label) for e in fall]


def test_sd9_channel_config_errors_fail_fast():
    frames = [{"dir": "cmd", "index": 0, "arg": 0}]
    wave = encode_sdio(frames, freq=1e6)
    with pytest.raises(ValueError, match="不存在"):
        run_sdio(wave, clk="NOPE")
    with pytest.raises(ValueError, match="不存在"):
        run_sdio(wave, cmd="NOPE")
    with pytest.raises(ValueError, match="同一通道"):
        run_sdio(wave, clk="SDCLK", cmd="SDCLK")
    single = DigitalWave.from_segments(("SDCLK",), 0b0, [], t_end=1e-6)
    with pytest.raises(ValueError, match="SDCMD"):
        run_sdio(single)


def test_sd9_idle_gaps_do_not_generate_events():
    frames = [
        {"idle": 50},
        {"dir": "cmd", "index": 0, "arg": 0},
        {"idle": 100},
        {"dir": "resp", "rtype": "r1", "index": 0, "arg": 0},
    ]
    events = run_sdio(encode_sdio(frames, freq=1e6, ncr_clocks=2))
    assert [e.kind for e in events] == ["sdio.command", "sdio.response"]
    assert all(not e.errors for e in events)
