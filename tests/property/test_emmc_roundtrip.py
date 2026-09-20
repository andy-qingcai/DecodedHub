"""eMMC 往返属性测试（矩阵 EM13–EM16，docs/60-testing.md）。"""

from __future__ import annotations

import random

from decodehub.decode.protocols.emmc.decode import EmmcDecodeNode
from decodehub.decode.protocols.emmc.encode import encode_emmc


def _params(**overrides):
    params = {name: decl.default for name, decl in EmmcDecodeNode.PARAMS.items()}
    params.update(clk="CLK", cmd="CMD")
    params.update(overrides)
    return params


def run_emmc(wave, **overrides):
    return EmmcDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _dat(width):
    return {f"dat{k}": f"DAT{k}" for k in range(width)}


def _random_txns(rng: random.Random, n: int, block: int = 32) -> list[dict]:
    txns = []
    for _ in range(n):
        data_cmd = rng.random() < 0.6
        # 索引避开 2/9/10（R2 长响应命令）：协议上它们只接 136 位响应，
        # 若配 48 位响应属发端违规，解码器按规格预期 136 位并无误；
        # 数据命令响应恒为 R1（R1b 忙只在非数据命令/写 token 后出现）
        txn = {
            "cmd": rng.choice([17, 24]) if data_cmd else rng.choice(
                [0, 1, 3, 4, 5, 6, 7, 8, 13, 16, 19, 21, 23, 30]),
            "arg": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32)]),
            "resp": (rng.choice(["r1", "r1", "r1b", "r3"]) if not data_cmd
                     else "r1"),
            "resp_word": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32)]),
        }
        if data_cmd:
            txn["data"] = rng.randbytes(block)
            if txn["cmd"] == 24:
                txn["wr_status"] = rng.choice(["ok", "ok", "ok", "crc", "wrerr"])
                if txn["wr_status"] == "ok" and rng.random() < 0.5:
                    txn["data_busy"] = rng.randint(1, 30)
        if rng.random() < 0.3:
            txn["busy_clocks"] = rng.randint(1, 20)
        txns.append(txn)
    return txns


def test_em13_random_txn_matrix_roundtrip():
    """decode(encode(x)) == x：随机事务 × 总线宽度 × idle，帧/块/忙零误差。"""
    for seed, width, idle in ((1, 1, 2), (2, 4, 0), (3, 8, 5)):
        rng = random.Random(seed)
        txns = _random_txns(rng, 25)
        truth = [dict(t) for t in txns]
        events = run_emmc(encode_emmc(txns, freq=1e6, width=width,
                                      idle_clocks=idle),
                          **_dat(width), block_len=32)
        cmds = [e for e in events if e.kind == "emmc.cmd"]
        assert [c.index for c in cmds] == [t["cmd"] for t in truth]
        assert [c.arg for c in cmds] == [t["arg"] for t in truth]
        rsps = [e for e in events if e.kind == "emmc.resp"]
        assert [r.word for r in rsps] == [t["resp_word"] for t in truth]
        assert [r.index for r in rsps] == [
            63 if t["resp"] == "r3" else t["cmd"] for t in truth]
        assert all(not e.errors for e in events
                   if e.kind in ("emmc.cmd", "emmc.resp"))
        for t, blk in zip([t for t in truth if "data" in t],
                          [e for e in events if e.kind == "emmc.data"]):
            assert bytes(blk.data_bytes) == t["data"]
            assert blk.status == t.get("wr_status", "")
            assert blk.errors == (["wr-error"]
                                  if t.get("wr_status") in ("crc", "wrerr")
                                  else [])
        busy = [e for e in events if e.kind == "emmc.busy"]
        expect_busy = sum(1 for t in truth
                          if (t["resp"] == "r1b" and t.get("busy_clocks", 0) >= 8)
                          or (t.get("wr_status") == "ok"
                              and t.get("data_busy", 0) >= 8))
        assert len(busy) == expect_busy
        ts = [(e.t_start, e.t_end) for e in events]
        assert ts == sorted(ts)


def test_em14_freq_and_perturbation_transparency():
    """位速率透明；混合 R2 长响应与数据相，freq ∈ {100k, 1M, 10M} 零误差。"""
    payload = bytes(range(64))
    cid = 0x15010053444D423148656C6C6F576F72
    txns = [
        {"cmd": 1, "arg": 0x40FF8080, "resp": "r3", "resp_word": 0xC0FF8080},
        {"cmd": 2, "arg": 0, "resp": "r2", "resp_payload": cid},
        {"cmd": 17, "arg": 0x0, "resp": "r1", "data": payload},
        {"cmd": 25, "arg": 0x0, "resp": "r1", "resp_word": 0x900,
         "data_blocks": [payload, payload], "wr_status": "ok",
         "data_busy": 12},
        {"cmd": 12, "arg": 0, "resp": "r1b", "busy_clocks": 15},
    ]
    for freq in (100e3, 1e6, 10e6):
        events = run_emmc(encode_emmc(txns, freq=freq, width=4),
                          **_dat(4), block_len=64)
        rsps = [e for e in events if e.kind == "emmc.resp"]
        assert bytes(rsps[1].data_bytes) == cid.to_bytes(16, "big")
        datas = [e for e in events if e.kind == "emmc.data"]
        assert [bytes(d.data_bytes) for d in datas] == \
            [payload, payload, payload]
        assert [d.block_no for d in datas] == [0, 0, 1]
        assert all(not d.errors for d in datas)
        assert [e.clocks for e in events if e.kind == "emmc.busy"] == \
            [13, 13, 15]   # token 末位 0 与忙游程连续，各 +1
        assert not [e for e in events if e.kind == "emmc.warn"]


def test_em15_error_injection_does_not_stop_stream():
    """每帧独立注入 CRC 错：错误字段诚实标注、数值照常解出、码流不断。"""
    rng = random.Random(7)
    txns = _random_txns(rng, 12, block=16)
    for i, t in enumerate(txns):
        if t["cmd"] in (17, 24) and "data" in t and i % 3 == 0:
            t["data_crc_error"] = True
        elif i % 4 == 1:
            t["cmd_crc_error"] = True
    events = run_emmc(encode_emmc(txns, freq=1e6, width=1),
                      dat0="DAT0", block_len=16)
    cmds = [e for e in events if e.kind == "emmc.cmd"]
    datas = [e for e in events if e.kind == "emmc.data"]
    assert len(cmds) == 12 and len(datas) == sum("data" in t for t in txns)
    data_no = 0
    for i, t in enumerate(txns):
        if "data" in t and t.get("data_crc_error"):
            blk = datas[data_no]
            assert blk.errors and not blk.crc_ok
            assert bytes(blk.data_bytes) == t["data"]   # 数值照常解出
        if "data" in t:
            data_no += 1
        if t.get("cmd_crc_error"):
            assert cmds[i].errors and not cmds[i].crc_ok
    assert [c.arg for c in cmds] == [t["arg"] for t in txns]   # 数值全解出


def test_em16_width_independent_semantics():
    """同一事务序列 1/4/8 位解出的帧语义一致（数据字节亦同）。"""
    txns = [
        {"cmd": 17, "arg": 0x1234, "resp": "r1", "resp_word": 0x900,
         "data": bytes(range(16))},
        {"cmd": 24, "arg": 0x4321, "resp": "r1", "data": b"\xFF" * 16,
         "wr_status": "crc"},
    ]
    ref = None
    for width in (1, 4, 8):
        events = run_emmc(encode_emmc(txns, freq=1e6, width=width),
                          **_dat(width), block_len=16)
        got = [(e.kind, e.index, e.arg, e.errors, e.status, bytes(e.data_bytes))
               for e in events if e.kind in ("emmc.cmd", "emmc.resp", "emmc.data")]
        got = [(k, i, a, list(er), s, b) for k, i, a, er, s, b in got]
        if ref is None:
            ref = got
        else:
            assert [(k, i, a, er, s, b) for k, i, a, er, s, b in got] == \
                [(k, i, a, list(er), s, b) for k, i, a, er, s, b in ref]
