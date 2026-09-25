"""MDIO 往返属性测试（矩阵 M1–M5，docs/60-testing.md）。"""

import random

from decodehub.decode.protocols.mdio.decode import MdioDecodeNode
from decodehub.decode.protocols.mdio.encode import encode_mdio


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


_C22_CASES = [(op, a1, a2, data)
              for op in ("read", "write")
              for a1 in (0x00, 0x1F)
              for a2 in (0x00, 0x1F)
              for data in (0x0000, 0xFFFF, 0x55AA)]


def test_m1_c22_field_matrix_boundaries():
    """CL22 读/写 × PHY/REG 边界 0x00/0x1F × data 边界 × preamble/idle 矩阵。"""
    for pre in (4, 32, 64):
        for idle in (0, 3):
            wave = encode_mdio(_C22_CASES, clause="c22", preamble=pre, idle_bits=idle)
            trs = transfers(run_mdio(wave))
            assert len(trs) == len(_C22_CASES)
            for t, (op, a1, a2, data) in zip(trs, _C22_CASES):
                assert (t.op, t.phyad, t.regad, t.data) == (op, a1, a2, data)
                assert t.clause == "c22" and not t.errors
                assert t.ta == ("z" if op == "read" else "10")
                # 帧间空闲 1 并入下一帧 preamble 游程（状态机精确计数）
                assert t.preamble_len in (pre, pre + idle)


def test_m1_no_preamble_back_to_back():
    cases = [("write", 0, 0, 0x0001), ("read", 31, 31, 0x8000)]
    wave = encode_mdio(cases, clause="c22", preamble=0)
    trs = transfers(run_mdio(wave, min_preamble_bits=0))
    assert [(t.op, t.phyad, t.regad, t.data) for t in trs] == cases
    assert all(t.preamble_len == 0 and not t.errors for t in trs)


def test_m2_c45_address_data_frames_and_read_values():
    """CL45 address+read / address+write 各自成事件；read_values 按序展开。"""
    for pre, min_pre in ((32, 1), (0, 0)):
        seq, expect = [], []
        for dev in (0x00, 0x1F):
            seq += [("address", 3, dev, 0x1234), ("read", 3, dev, 0xCAFE),
                    ("write", 3, dev, 0xBEEF)]
            expect += [("address", 3, dev, 0x1234), ("read", 3, dev, 0xCAFE),
                       ("write", 3, dev, 0xBEEF)]
        wave = encode_mdio(seq, clause="c45", preamble=pre,
                           read_values=[0xCAFE, 0xCAFE])
        trs = transfers(run_mdio(wave, min_preamble_bits=min_pre))
        assert len(trs) == len(seq)
        assert [t.op for t in trs[:3]] == ["address", "read", "write"]
        for t, (op, prt, dev, data) in zip(trs, expect):
            assert (t.op, t.prtad, t.devad) == (op, prt, dev)
            assert t.clause == "c45" and not t.errors
            assert t.data == (0xCAFE if op == "read" else data)
            assert t.ta == ("z" if op in ("read", "postread") else "10")
            if pre == 0:
                assert t.preamble_len == 0


def test_m2_postread_uses_read_values():
    seq = [("address", 1, 2, 0x10), ("postread", 1, 2, 0)]
    wave = encode_mdio(seq, clause="c45", read_values=[0x7FFF])
    trs = transfers(run_mdio(wave))
    assert [t.op for t in trs] == ["address", "postread"]
    assert trs[1].data == 0x7FFF and trs[1].ta == "z" and not trs[1].errors


def test_m3_random_matrix_freq_transparent():
    """随机事务矩阵 ×40（读/写 × 随机地址/数据）× freq {100k, 1M, 10M}。"""
    for clause, seed, ops in (("c22", 11, ("read", "write")),
                              ("c45", 22, ("address", "write", "read", "postread"))):
        rng = random.Random(seed)
        items = [(rng.choice(ops), rng.randint(0, 31), rng.randint(0, 31),
                  rng.choice([0x0000, 0xFFFF, 0x55AA, rng.getrandbits(16)]))
                 for _ in range(40)]
        for freq in (100e3, 1e6, 10e6):
            wave = encode_mdio(items, clause=clause, preamble=32, freq=freq)
            trs = transfers(run_mdio(wave))
            assert len(trs) == len(items)
            for t, (op, a1, a2, data) in zip(trs, items):
                assert (t.op, t.data) == (op, data)
                addrs = (t.phyad, t.regad) if clause == "c22" else (t.prtad, t.devad)
                assert addrs == (a1, a2)
                assert t.clause == clause and not t.errors


def test_m4_jitter_scan_within_tolerance():
    cases = [("read", 3, 31, 0xA55A), ("write", 1, 2, 0x0F0F)]
    for ui in (0.05, 0.1, 0.2):
        wave = encode_mdio(cases, clause="c22", jitter_ui=ui)
        trs = transfers(run_mdio(wave))
        assert [(t.phyad, t.regad, t.data) for t in trs] == \
            [(3, 31, 0xA55A), (1, 2, 0x0F0F)]
        assert all(not t.errors for t in trs)


def test_m5_st_injection_recovery_property():
    """ST 位损坏帧强制 c22 下产生 st 告警、本身不解出；好帧按序零误差恢复。"""
    rng = random.Random(33)
    good = [("write", rng.randint(0, 31), rng.randint(0, 31), rng.getrandbits(16))
            for _ in range(6)]
    seq = []
    for i, g in enumerate(good):
        seq.append(g)
        if i in (1, 4):
            seq.append({"op": "write", "addr1": rng.randint(0, 31),
                        "addr2": rng.randint(0, 31), "data": rng.getrandbits(16),
                        "st_error": True})
    events = run_mdio(encode_mdio(seq, clause="c22", preamble=32), clause="c22")
    assert len(warns(events, "st")) >= 2
    # 坏帧残骸可能产生诚实标注的垃圾事件；好帧必须在其中按序全部干净解出
    hit = 0
    for t in transfers(events):
        if hit < len(good) and not t.errors and \
                (t.op, t.phyad, t.regad, t.data) == good[hit]:
            hit += 1
    assert hit == len(good)
