"""MDIO（IEEE 802.3 CL22/CL45）被动解码器回归（矩阵 M5–M11，docs/60-testing.md）。"""

import pytest

from decodehub.decode.capabilities import protocol_catalog
from decodehub.decode.protocols.mdio.decode import MdioDecodeNode
from decodehub.decode.protocols.mdio.encode import encode_mdio
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in MdioDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_mdio(wave, **overrides):
    return MdioDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def transfers(events):
    return [e for e in events if e.kind == "mdio.transfer"]


def warns(events, code):
    return [e for e in events if e.kind == "mdio.warn" and code in e.errors]


def _cut(wave: DigitalWave, cut_t: float) -> DigitalWave:
    """保留 cut_t 之前的跳变沿并把 t_end 提前（采集尾截断，swd W5 同款拼装）。"""
    m = wave.edges_t < cut_t
    return DigitalWave(channels=wave.channels, initial=wave.initial,
                       t_start=wave.t_start, edges_t=wave.edges_t[m],
                       edges_levels=wave.edges_levels[m], t_end=cut_t)


# ---------------------------------------------------------------- M5 错误注入 ---

def test_m5_st_corruption_forced_clause_warns_and_recovers():
    """强制 c22 下 ST 损坏 → st 告警（残骸全停在 ST 校验）；坏帧不解出；后续帧恢复。"""
    wave = encode_mdio([
        ("write", 0x15, 2, 0xBEEF),
        {"op": "write", "addr1": 3, "addr2": 4, "data": 0x00FF, "st_error": True},
        ("write", 5, 6, 0x0F0F),
    ])
    events = run_mdio(wave, clause="c22")
    trs = transfers(events)
    assert [(t.phyad, t.regad, t.data) for t in trs] == \
        [(0x15, 2, 0xBEEF), (5, 6, 0x0F0F)]
    assert all(not t.errors for t in trs)
    assert len(warns(events, "st")) >= 1
    assert all(e.errors == ["st"] for e in warns(events, "st"))
    assert not warns(events, "op")   # 残骸候选全部被 ST 校验拦截


def test_m5_invalid_op_injection_warns_and_recovers():
    wave = encode_mdio([
        ("write", 1, 2, 0x1111),
        {"op": "write", "addr1": 3, "addr2": 4, "data": 0xBEEF, "op_error": True},
        ("write", 5, 6, 0x0F0F),
    ])
    events = run_mdio(wave)
    assert len(warns(events, "op")) >= 1
    # 损坏帧不被解成它自己；最后一帧干净恢复
    assert not any((t.phyad, t.regad, t.data) == (3, 4, 0xBEEF)
                   for t in transfers(events))
    last = transfers(events)[-1]
    assert (last.phyad, last.regad, last.data) == (5, 6, 0x0F0F)
    assert not last.errors


def test_m5_ta_error_field_keeps_data():
    wave = encode_mdio([{"op": "write", "addr1": 1, "addr2": 2,
                         "data": 0xABCD, "ta_error": True}])
    (t,) = transfers(run_mdio(wave))
    assert t.errors == ["ta"] and t.ta == "00" and t.data == 0xABCD


# ------------------------------------------------------------------ M6 截断 ---

_BIT_T = 1e-6  # encode_mdio 缺省 freq=1e6


def test_m6_truncated_mid_data_phase():
    wave = encode_mdio([("read", 3, 31, 0xA55A)])
    events = run_mdio(_cut(wave, wave.t_end - 4 * _BIT_T))  # 末 4 个数据位缺失
    (t,) = transfers(events)
    assert t.errors == ["truncated"] and t.data is None
    assert (t.clause, t.op, t.phyad, t.regad, t.ta) == ("c22", "read", 3, 31, "z")


def test_m6_truncated_mid_address_phase():
    wave = encode_mdio([("write", 3, 31, 0xA55A)])
    # 保留 preamble+ST+OP+3 位地址，其余 7+2+16 = 25 位截去
    events = run_mdio(_cut(wave, wave.t_end - 25 * _BIT_T))
    (t,) = transfers(events)          # ADDR 相起截断 → transfer + truncated
    assert t.errors == ["truncated"] and t.data is None
    assert (t.clause, t.op) == ("c22", "write") and t.preamble_len == 32


def test_m6_truncated_in_st_phase():
    wave = encode_mdio([("write", 3, 31, 0xA55A)])
    # 保留 preamble + ST 首位（候选 0），ST 次位起截去
    events = run_mdio(_cut(wave, wave.t_start + 33 * _BIT_T))
    assert transfers(events) == []
    (w,) = warns(events, "truncated")
    assert w.t_start >= wave.t_start


# ------------------------------------------------------------- M7 配置错误 ---

def test_m7_channel_configuration_errors_raise():
    wave = encode_mdio([("read", 3, 31, 1)])
    with pytest.raises(ValueError, match="不存在"):
        run_mdio(wave, mdc="NOPE")
    with pytest.raises(ValueError, match="不存在"):
        run_mdio(wave, mdio="NOPE")
    with pytest.raises(ValueError, match="同一通道"):
        run_mdio(wave, mdc="MDC", mdio="MDC")
    with pytest.raises(ValueError, match="MDIO"):
        run_mdio(wave.select(["MDC"]))


# ------------------------------------------------- M8 独立锚点（不经 encode.py）---

def test_m8_handcrafted_wave_frame_layout():
    """手工逐沿构造 CL22 读帧：布局/MSB 先行/读 TA 跳过不依赖编码器自证。"""
    bit_t = 2e-6
    bits = ([1] * 4                                  # preamble 4×1
            + [0, 1]                                 # ST=01
            + [1, 0]                                 # OP=read
            + [0, 0, 0, 1, 0]                        # PHYAD=2
            + [1, 1, 1, 1, 1]                        # REGAD=31
            + [1, 1]                                 # TA=Z（上拉 1 建模）
            + [1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0])  # 0xA55A
    segs, t = [], 0.0
    for b in bits:
        t += bit_t / 2
        segs.append((t, b << 1))          # MDC 下降沿驱动 MDIO
        t += bit_t / 2
        segs.append((t, (b << 1) | 1))    # 上升沿 = 采样点
    wave = DigitalWave.from_segments(("MDC", "MDIO"), 0b10, segs, t_end=t)
    (tr,) = transfers(run_mdio(wave))
    assert (tr.clause, tr.op, tr.phyad, tr.regad) == ("c22", "read", 2, 31)
    assert tr.data == 0xA55A and tr.ta == "z" and tr.preamble_len == 4
    assert not tr.errors


# --------------------------------------------- M9 ST 误路由钉死 / 强制 clause ---

def test_m9_auto_mode_st_corruption_misroutes_as_c45():
    """auto 无法检出 ST 损坏（00 同是合法 ST）：等长帧误路由为 c45，下一帧重锚。"""
    wave = encode_mdio([
        ("write", 1, 2, 0x00FF),
        {"op": "write", "addr1": 3, "addr2": 4, "data": 0x1234, "st_error": True},
        ("write", 5, 6, 0x0F0F),
    ])
    trs = transfers(run_mdio(wave))  # clause=auto
    assert len(trs) == 3
    assert trs[0].clause == "c22" and trs[2].clause == "c22"
    assert trs[2].errors == []       # 等长帧 → 下一帧 preamble 自然重锚
    mid = trs[1]
    assert (mid.clause, mid.op) == ("c45", "write")
    assert (mid.prtad, mid.devad, mid.data) == (3, 4, 0x1234)


def test_m9_forced_clause_rejects_foreign_stream():
    w45 = encode_mdio([("address", 0, 1, 2), ("write", 0, 1, 3)], clause="c45")
    events = run_mdio(w45, clause="c22")
    assert warns(events, "st")
    assert not any(t.errors == [] for t in transfers(events)) or not transfers(events)
    events = run_mdio(encode_mdio([("read", 0, 1, 4)]), clause="c45")
    assert warns(events, "st")
    assert not any(t.errors == [] for t in transfers(events)) or not transfers(events)


# ---------------------------------------------------- M10 preamble 参数边界 ---

def test_m10_no_preamble_back_to_back_frames():
    wave = encode_mdio([("write", 1, 2, 0xF00F), ("write", 3, 4, 0x0FF0)],
                       preamble=0)
    trs = transfers(run_mdio(wave, min_preamble_bits=0))
    assert [(t.phyad, t.regad, t.data) for t in trs] == \
        [(1, 2, 0xF00F), (3, 4, 0x0FF0)]
    assert all(t.preamble_len == 0 and not t.errors for t in trs)


def test_m10_preamble_below_threshold_is_honestly_rejected():
    wave = encode_mdio([("write", 1, 2, 0xF00F)], preamble=2)
    events = run_mdio(wave, min_preamble_bits=3)
    assert not [t for t in transfers(events)
                if (t.phyad, t.regad, t.data) == (1, 2, 0xF00F)]


# ------------------------------------------- M11 有序性 / schema / 能力目录 ---

def test_m11_events_time_ordered_and_schema_valid():
    wave = encode_mdio([
        ("read", 3, 31, 0xA55A),
        {"op": "write", "addr1": 3, "addr2": 4, "data": 0x00FF, "op_error": True},
        ("write", 5, 6, 0x0F0F),
        ("read", 0, 0, 0x0001),
    ])
    events = run_mdio(wave)
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)
    assert [e.to_dict()["kind"] for e in events]  # to_dict 过 schema 校验
    # op 损坏帧的残骸可能产生诚实标注的垃圾事件；干净 transfer 须含全部好帧
    clean = [t for t in transfers(events) if not t.errors]
    assert (clean[0].phyad, clean[0].regad, clean[0].data) == (3, 31, 0xA55A)
    assert any((t.phyad, t.regad, t.data) == (5, 6, 0x0F0F) for t in clean)
    assert (clean[-1].phyad, clean[-1].regad, clean[-1].data) == (0, 0, 0x0001)


def test_m11_capability_catalog_derives_mdio():
    cat = protocol_catalog()
    entry = cat["mdio"]
    assert entry["roles"] == ["mdc", "mdio"]
    assert entry["needs"] == {"min_digital": 2}
    assert entry["hint"]
    assert set(entry["params"]) >= {"mdc", "mdio", "min_preamble_bits", "clause"}
    assert all(entry["params"].values())
