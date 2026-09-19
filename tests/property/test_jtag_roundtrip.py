"""JTAG 往返属性测试（矩阵 JT10–JT12，docs/60-testing.md）。

decode(encode(x, cfg), cfg) == x：随机 TAP 操作序列（复位/空闲/IR/DR 扫描
混合）× 位速率透明 × 事件全局有序。
"""

import random

from decodehub.decode.protocols.jtag.decode import JtagDecodeNode
from decodehub.decode.protocols.jtag.encode import encode_jtag


def _params(**overrides):
    params = {name: decl.default for name, decl in JtagDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_jtag(wave, **overrides):
    return JtagDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _random_ops(rng: random.Random, n: int) -> list[dict]:
    ops: list[dict] = []
    for _ in range(n):
        r = rng.random()
        if r < 0.15:
            ops.append({"reset": True})
        elif r < 0.3:
            ops.append({"idle": rng.randint(1, 6)})
        else:
            reg = rng.choice(["ir", "dr"])
            length = rng.choice([1, 2, 3, 4, 7, 8, 16, 32])
            op = {"scan": reg, "length": length,
                  "tdi": rng.choice([0, 1, rng.getrandbits(length),
                                     rng.getrandbits(length)])}
            if rng.random() < 0.6:
                op["tdo"] = rng.choice([0, rng.getrandbits(length)])
            ops.append(op)
    return ops


def test_jt10_random_operation_matrix_roundtrip():
    for seed in (1, 2, 3):
        rng = random.Random(seed)
        ops = _random_ops(rng, 40)
        wave = encode_jtag(ops, freq=1e6)
        events = run_jtag(wave)
        got = [(e.kind.replace("jtag.", ""), e.reg, e.length, e.tdi, e.tdo)
               for e in events if e.kind in ("jtag.ir_scan", "jtag.dr_scan")]
        # 只要波形带 TDO 通道就照实采集：未指明 tdo 的扫描线上拉读全 1
        has_tdo = "TDO" in wave.channels
        truth = []
        for o in ops:
            if "scan" not in o:
                continue
            if o.get("tdo") is not None:
                tdo = o["tdo"]
            elif has_tdo:
                tdo = (1 << o["length"]) - 1
            else:
                tdo = None
            truth.append((o["scan"] + "_scan", o["scan"], o["length"], o["tdi"], tdo))
        assert got == truth
        resets = [e for e in events if e.kind == "jtag.reset"]
        assert len(resets) == len([o for o in ops if "reset" in o])
        assert not [e for e in events if e.errors]
        ts = [(e.t_start, e.t_end) for e in events]
        assert ts == sorted(ts)


def test_jt11_freq_transparent():
    ops = [{"scan": "ir", "tdi": 0xE1, "length": 8, "tdo": 0x89},
           {"scan": "dr", "tdi": 0x12345678, "length": 32, "tdo": 0x9ABCDEF0}]
    for freq in (100e3, 1e6, 10e6):
        events = run_jtag(encode_jtag(ops, freq=freq))
        ir, dr = [e for e in events if e.kind.startswith("jtag.") and e.reg]
        assert (ir.tdi, ir.tdo) == (0xE1, 0x89)
        assert (dr.tdi, dr.tdo) == (0x12345678, 0x9ABCDEF0)
        assert not [e for e in events if e.errors]


def test_jt12_dense_back_to_back_operations_ordered():
    ops = []
    for k in range(10):
        ops += [{"scan": "dr", "tdi": k & 0xF, "length": 4, "tdo": (k + 1) & 0xF},
                {"idle": 1}]
    ops.append({"reset": True})
    events = run_jtag(encode_jtag(ops, freq=2e6))
    drs = [e for e in events if e.kind == "jtag.dr_scan"]
    assert [d.tdi for d in drs] == list(range(10))
    assert [d.tdo for d in drs] == [(k + 1) & 0xF for k in range(10)]
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)
    assert not [e for e in events if e.errors]
