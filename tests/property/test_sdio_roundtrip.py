"""SDIO 往返属性测试（矩阵 SD10–SD12，docs/60-testing.md）。

decode(encode(x, cfg + 扰动), cfg) == x：随机命令/应答对话矩阵 × NCR 间隔 ×
位速率透明 × 时钟漂移。
"""

import random

from decodehub.decode.protocols.sdio.decode import SdioDecodeNode
from decodehub.decode.protocols.sdio.encode import encode_sdio

# 上下文表（与解码器权威表一致，测试侧独立抄写）：请求索引 → 应答类型
_RESP = {2: "r2", 9: "r2", 10: "r2", 3: "r6", 5: "r4", 8: "r7",
         41: "r3", 52: "r5", 53: "r5"}


def _params(**overrides):
    params = {name: decl.default for name, decl in SdioDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_sdio(wave, **overrides):
    return SdioDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _random_conversation(rng: random.Random, n: int) -> list[dict]:
    frames: list[dict] = []
    for _ in range(n):
        idx = rng.choice([0, 2, 3, 5, 8, 9, 10, 16, 17, 52, 53, 55, 41])
        frames.append({"dir": "cmd", "index": idx,
                       "arg": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32),
                                          rng.getrandbits(32)])})
        rtype = _RESP.get(idx, "r1")
        if rtype == "r2":
            frames.append({"dir": "resp", "rtype": "r2",
                           "payload": rng.choice([0, rng.getrandbits(120),
                                                  rng.getrandbits(120)])})
        else:
            frames.append({"dir": "resp", "rtype": rtype, "index": idx,
                           "arg": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32)])})
    return frames


def test_sd10_random_conversation_matrix_roundtrip():
    """decode(encode(x)) == x：全响应类型 × 随机参数 × NCR {2, 4, 8}。"""
    for seed, ncr in ((1, 4), (2, 2), (3, 8)):
        rng = random.Random(seed)
        frames = _random_conversation(rng, 40)
        wave = encode_sdio(frames, freq=1e6, ncr_clocks=ncr)
        events = run_sdio(wave)
        cmds = [e for e in events if e.kind == "sdio.command"]
        resps = [e for e in events if e.kind == "sdio.response"]
        truth_cmds = [f for f in frames if f["dir"] == "cmd"]
        truth_resps = [f for f in frames if f["dir"] == "resp"]
        assert len(cmds) == len(truth_cmds) and len(resps) == len(truth_resps)
        for c, t in zip(cmds, truth_cmds):
            assert (c.index, c.arg, c.crc_ok) == (t["index"], t["arg"], True)
            assert not c.errors
        for r, t in zip(resps, truth_resps):
            assert r.rtype == t["rtype"]
            if t["rtype"] == "r2":
                assert r.payload == t["payload"]
                assert r.arg == t["payload"] & 0xFFFFFFFF   # arg = 载荷低 32 位
            elif t["rtype"] in ("r3", "r4"):
                assert r.arg == t.get("arg", 0)
                assert r.crc_ok is None and r.index == 63
            else:
                assert r.arg == t.get("arg", 0)
                assert r.crc_ok is True and r.index == t["index"]
            assert not r.errors
        ts = [(e.t_start, e.t_end) for e in events]
        assert ts == sorted(ts)


def test_sd11_freq_and_drift_transparent():
    frames = [
        {"dir": "cmd", "index": 2, "arg": 0},
        {"dir": "resp", "rtype": "r2", "payload": 0x123456789ABCDEF011223344},
        {"dir": "cmd", "index": 53, "arg": 0x88000200},
        {"dir": "resp", "rtype": "r5", "index": 53, "arg": 0x0A01},
    ]
    for freq in (100e3, 1e6, 25e6):
        for drift in (0.0, 500.0):
            events = run_sdio(encode_sdio(frames, freq=freq, drift_ppm=drift))
            resps = [e for e in events if e.kind == "sdio.response"]
            assert resps[0].payload == frames[1]["payload"]
            assert resps[1].arg == 0x0A01 and resps[1].flags == 0x0A
            assert all(not e.errors for e in events)


def test_sd12_idle_interleaves_and_event_ordering():
    frames = [
        {"idle": 30},
        {"dir": "cmd", "index": 5, "arg": 0x00FF8000},
        {"idle": 12},
        {"dir": "resp", "rtype": "r4", "arg": 0xC5FF8000},
        {"idle": 3},
        {"dir": "cmd", "index": 52, "arg": 0x87F80000},
        {"dir": "resp", "rtype": "r5", "index": 52, "arg": 0x0AC3},
        {"idle": 44},
    ]
    events = run_sdio(encode_sdio(frames, freq=2e6, ncr_clocks=2))
    assert [e.kind for e in events if e.kind != "sdio.warn"] == \
        ["sdio.command", "sdio.response", "sdio.command", "sdio.response"]
    assert not [e for e in events if e.errors]
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)
