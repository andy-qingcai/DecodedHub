"""SWD 往返属性测试（矩阵 W8–W10，docs/60-testing.md）。"""

import random

from decodehub.decode.protocols.swd.decode import SwdDecodeNode
from decodehub.decode.protocols.swd.encode import encode_swd


def _params(**overrides):
    params = {name: decl.default for name, decl in SwdDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_swd(wave, **overrides):
    return SwdDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def transfers(events):
    return [e for e in events if e.kind == "swd.transfer"]


def _random_packets(rng: random.Random, n: int) -> list[dict]:
    pkts = []
    for _ in range(n):
        pkts.append({
            "apndp": rng.randint(0, 1),
            "rnw": rng.randint(0, 1),
            "addr": rng.choice([0x0, 0x4, 0x8, 0xC]),
            "ack": "ok",
            "data": rng.choice([0x00000000, 0xFFFFFFFF,
                                rng.getrandbits(32), rng.getrandbits(32)]),
        })
    return pkts


def test_w8_random_packet_matrix_roundtrip():
    """decode(encode(x)) == x：DP/AP × 读/写 × 全地址 × 边界数据，含背靠背。"""
    for seed, idle in ((1, 2), (2, 0), (3, 5)):
        rng = random.Random(seed)
        pkts = _random_packets(rng, 40)
        truth = [dict(p) for p in pkts]
        wave = encode_swd(pkts, freq=1e6, idle_clocks=idle)
        trs = transfers(run_swd(wave))
        assert len(trs) == len(truth)
        for t, p in zip(trs, truth):
            assert (t.apndp, t.rnw, t.addr, t.ack, t.data) == \
                (p["apndp"], p["rnw"], p["addr"], "ok", p["data"])
            assert not t.errors
        assert all("swd.reset" != e.kind for e in run_swd(wave))


def test_w9_freq_matrix_is_transparent():
    pkts = [{"apndp": 0, "rnw": 0, "addr": 0x0, "ack": "ok", "data": 0x55AA55AA},
            {"apndp": 1, "rnw": 1, "addr": 0xC, "ack": "ok", "data": 0x01020304}]
    for freq in (100e3, 1e6, 10e6):
        trs = transfers(run_swd(encode_swd(pkts, freq=freq)))
        assert [t.data for t in trs] == [0x55AA55AA, 0x01020304]
        assert all(not t.errors for t in trs)


def test_w10_line_resets_interleaved_are_recoverable():
    # reset 注入 ≥51 时钟：规格要求 line reset >50 个时钟（阈值默认 51）
    rng = random.Random(7)
    pkts = _random_packets(rng, 12)
    for i in (0, 5, 11):
        pkts[i] = {"reset": rng.choice([51, 64, 100]), **pkts[i]}
    truth = [dict(p) for p in pkts]
    events = run_swd(encode_swd(pkts, idle_clocks=1))
    resets = [e for e in events if e.kind == "swd.reset"]
    assert len(resets) == 3 and all(r.clocks >= 51 for r in resets)
    trs = transfers(events)
    assert len(trs) == len(truth)
    for t, p in zip(trs, truth):
        assert (t.apndp, t.rnw, t.addr, t.data) == (p["apndp"], p["rnw"], p["addr"], p["data"])
        assert not t.errors


def test_w11_attach_style_sequence_interleaves_cleanly():
    """附着序列（TAP 复位 + 0xE79E 魔数）+ 复位 + 混合应答包全链路零误报。"""
    pkts = [
        {"jtag_to_swd": 60, "apndp": 0, "rnw": 1, "addr": 0x0,
         "ack": "ok", "data": 0xBAADF00D},
        {"apndp": 1, "rnw": 0, "addr": 0x4, "ack": "ok", "data": 0x1},
        {"reset": 55, "apndp": 0, "rnw": 1, "addr": 0x8, "ack": "wait"},
        {"apndp": 0, "rnw": 0, "addr": 0xC, "ack": "ok", "data": 0x2},
    ]
    events = run_swd(encode_swd(pkts, idle_clocks=1))
    assert len([e for e in events if e.kind == "swd.jtag_to_swd"]) == 1
    assert not [e for e in events if e.errors == ["req-framing"]]
    trs = transfers(events)
    assert len(trs) == 4
    assert trs[0].data == 0xBAADF00D and not trs[0].errors
    assert trs[2].ack == "wait" and trs[2].errors == ["wait"]
    assert trs[3].data == 0x2 and not trs[3].errors
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)


def test_w10_ack_variety_roundtrip():
    rng = random.Random(11)
    pkts = [
        {"apndp": 0, "rnw": 1, "addr": 0x0, "ack": "wait"},
        {"apndp": 1, "rnw": 0, "addr": 0x4, "ack": "fault"},
        {"apndp": 0, "rnw": 0, "addr": 0x8, "ack": 0b000},
        {"apndp": 1, "rnw": 1, "addr": 0xC, "ack": "ok", "data": rng.getrandbits(32)},
    ]
    events = run_swd(encode_swd(pkts, idle_clocks=2))
    trs = transfers(events)
    assert [t.ack for t in trs] == ["wait", "fault", "bad", "ok"]
    assert [t.errors for t in trs[:3]] == [["wait"], ["fault"], ["ack-invalid"]]
    assert not trs[3].errors and trs[3].data == pkts[3]["data"]
