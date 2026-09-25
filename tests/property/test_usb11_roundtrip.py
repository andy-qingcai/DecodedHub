"""USB 1.1 往返属性测试（矩阵 USB1–USB11，docs/60-testing.md）。"""

import random

from decodehub.decode.protocols.usb11.decode import Usb11DecodeNode
from decodehub.decode.protocols.usb11.encode import encode_usb11


def _params(**overrides):
    params = {name: decl.default for name, decl in Usb11DecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_usb11(wave, **overrides):
    return Usb11DecodeNode().run({"in": wave}, _params(**overrides))["out"]


def packets_of(events):
    return [e for e in events if e.kind != "usb11.warn"]


# ---- USB1：fs token 矩阵（IN/OUT/SETUP × addr/endp 边界）------------------

def test_usb1_fs_token_matrix():
    pkts = [{"type": "token", "pid": pid, "addr": addr, "endp": endp}
            for pid in ("IN", "OUT", "SETUP")
            for addr, endp in ((0x00, 0), (0x7F, 15), (0x35, 2))]
    for e, p in zip(packets_of(run_usb11(encode_usb11(pkts))), pkts):
        assert e.kind == "usb11.token" and e.errors == []
        assert (e.pid, e.addr, e.endp) == (p["pid"], p["addr"], p["endp"])
        assert e.crc_ok and e.pid_byte == e.pid_byte  # 字段存在性


# ---- USB2：ls 极性全类型往返；fs/ls 错配诚实解出空集 ------------------------

def test_usb2_ls_polarity_and_speed_mismatch():
    pkts = [
        {"type": "token", "pid": "IN", "addr": 0x42, "endp": 1},
        {"type": "sof", "frame": 100},
        {"type": "data", "pid": "DATA1", "data": [0x00, 0xFF, 0x55]},
        {"type": "handshake", "pid": "NAK"},
    ]
    evs = run_usb11(encode_usb11(pkts, speed="ls"), speed="ls")
    assert len(packets_of(evs)) == 4
    assert all(not e.errors for e in evs)
    # LS 波形按 fs 解码：位时间 8× 越出标称界定 → 无事件（fs/ls 不混接）
    assert run_usb11(encode_usb11(pkts, speed="ls"), speed="fs") == []
    assert run_usb11(encode_usb11(pkts, speed="fs"), speed="ls") == []


# ---- USB3：data 长度 0/8/64/1023 × 四种 DATA PID × 全 0/全 FF 边界载荷 ------

def test_usb3_data_lengths_and_boundary_payloads():
    cases = []
    for pid in ("DATA0", "DATA1", "DATA2", "MDATA"):
        for n in (0, 8, 64):
            cases.append({"type": "data", "pid": pid, "data": [0xA5] * n})
    cases.append({"type": "data", "data": [0x00] * 64})    # 全 0（CRC 下界）
    cases.append({"type": "data", "data": [0xFF] * 64})    # 全 FF（填充边界）
    cases.append({"type": "data", "data": [(i * 7 + 3) & 0xFF for i in range(1023)]})  # 规格上限
    evs = run_usb11(encode_usb11(cases))
    got = packets_of(evs)
    assert len(got) == len(cases)
    for e, p in zip(got, cases):
        assert e.kind == "usb11.data" and not e.errors and e.crc_ok
        assert e.pid == p.get("pid", "DATA0")
        assert bytes(e.data_bytes) == bytes(p["data"])
    assert all(e.kind != "usb11.warn" for e in evs)


# ---- USB4：SOF 帧号边界（0 / 1 / 2047）-------------------------------------

def test_usb4_sof_frame_boundaries():
    pkts = [{"type": "sof", "frame": f} for f in (0, 1, 2047, 12345 % 2048)]
    for e, p in zip(packets_of(run_usb11(encode_usb11(pkts))), pkts):
        assert e.kind == "usb11.sof" and not e.errors and e.crc_ok
        assert e.frame == p["frame"]


# ---- USB5：随机混合矩阵 ×40 × idle 0/2/5 × 钟差 ±2% -------------------------

def _random_packets(rng: random.Random, n: int) -> list[dict]:
    out = []
    for _ in range(n):
        t = rng.choice(["token", "sof", "data", "handshake"])
        if t == "token":
            out.append({"type": "token", "pid": rng.choice(("IN", "OUT", "SETUP")),
                        "addr": rng.choice((0, 0x7F, rng.getrandbits(7))),
                        "endp": rng.choice((0, 15, rng.getrandbits(4)))})
        elif t == "sof":
            out.append({"type": "sof",
                        "frame": rng.choice((0, 2047, rng.getrandbits(11)))})
        elif t == "data":
            data = [rng.choice((0x00, 0xFF, rng.getrandbits(8), rng.getrandbits(8)))
                    for _ in range(rng.choice((0, 1, 8, 64, 200)))]
            out.append({"type": "data",
                        "pid": rng.choice(("DATA0", "DATA1", "DATA2", "MDATA")),
                        "data": data})
        else:
            out.append({"type": "handshake",
                        "pid": rng.choice(("ACK", "NAK", "STALL", "NYET"))})
    return out


def test_usb5_random_mixed_matrix():
    """decode(encode(x)) == x：全包型 × 填充密集边界字节 × idle 0/2/5 ×
    发端钟差 ±2%（解码端逐包由 SYNC 重估位时间，应被吸收）。"""
    for seed, idle, drift in ((11, 0, 0), (12, 2, 20000), (13, 5, -15000)):
        rng = random.Random(seed)
        pkts = _random_packets(rng, 40)
        wave = encode_usb11(pkts, idle_bits=idle, drift_ppm=drift)
        evs = run_usb11(wave)
        got = packets_of(evs)
        assert len(got) == len(pkts), (seed, len(got), len(pkts))
        for e, p in zip(got, pkts):
            assert not e.errors, (p, e.label, e.errors)
            if p["type"] == "token":
                assert (e.kind, e.pid, e.addr, e.endp) == \
                    ("usb11.token", p["pid"], p["addr"], p["endp"])
            elif p["type"] == "sof":
                assert (e.kind, e.frame) == ("usb11.sof", p["frame"])
            elif p["type"] == "data":
                assert e.kind == "usb11.data" and e.crc_ok
                assert bytes(e.data_bytes) == bytes(p["data"])
            else:
                assert (e.kind, e.pid) == ("usb11.handshake", p["pid"])
        assert all(ev.kind != "usb11.warn" for ev in evs)
        assert evs == sorted(evs, key=lambda e: (e.t_start, e.t_end))  # 全局有序


# ---- USB6：stuff_error 注入 → bitstuff（违规位保留，载荷可恢复）-------------

def test_usb6_stuff_error_recovers_payload_bits():
    """含 0x7F 字节 → 首个填充位后随 1：撤填充位 → 6 连 1 后非 0 → `bitstuff`。
    解码端保留违规位 → 载荷位原样恢复（CRC 仍成立）；后续包零误差。"""
    pkts = [
        {"type": "token", "pid": "OUT", "addr": 5, "endp": 2},
        {"type": "data", "data": [0x7F, 0x55], "stuff_error": True},
        {"type": "handshake", "pid": "ACK"},
    ]
    evs = run_usb11(encode_usb11(pkts))
    got = packets_of(evs)
    assert [e.kind for e in got] == ["usb11.token", "usb11.data", "usb11.handshake"]
    d = got[1]
    assert d.errors == ["bitstuff"] and d.crc_ok
    assert bytes(d.data_bytes) == bytes([0x7F, 0x55])
    assert not got[0].errors and not got[2].errors   # 前后包不受影响


# ---- USB7：corrupt_crc 注入 → crc5/crc16（数值照常解出，不中断）------------

def test_usb7_crc_injections():
    pkts = [
        {"type": "token", "pid": "SETUP", "addr": 0x10, "endp": 3},
        {"type": "data", "data": [0x11, 0x22]},
        {"type": "handshake", "pid": "ACK"},
        {"type": "sof", "frame": 9},
    ]
    evs = run_usb11(encode_usb11(pkts, corrupt_crc="crc5"))
    got = packets_of(evs)
    assert got[0].errors == ["crc5"] and got[0].crc_ok is False
    assert (got[0].addr, got[0].endp) == (0x10, 3)          # 字段照常解出
    assert got[1].errors == [] and got[2].errors == []      # 其余包不受影响
    assert got[3].errors == ["crc5"] and got[3].frame == 9
    evs = run_usb11(encode_usb11(pkts, corrupt_crc="crc16"))
    got = packets_of(evs)
    assert got[1].errors == ["crc16"] and got[1].crc_ok is False
    assert bytes(got[1].data_bytes) == bytes([0x11, 0x22])
    assert got[0].errors == [] and got[2].errors == []


# ---- USB8：PID 反码损坏 → pid（按 nibble 照常分类，不中断）-----------------

def test_usb8_pid_complement_error():
    pkts = [
        {"type": "token", "pid": "IN", "addr": 2, "endp": 1, "pid_error": True},
        {"type": "data", "pid_error": True, "data": [0xAB]},
        {"type": "handshake", "pid": "STALL"},
    ]
    evs = run_usb11(encode_usb11(pkts))
    got = packets_of(evs)
    assert [(e.pid, e.errors) for e in got] == [
        ("IN", ["pid"]), ("DATA0", ["pid"]), ("STALL", [])]
    assert got[0].addr == 2 and got[0].endp == 1
    assert bytes(got[1].data_bytes) == bytes([0xAB]) and got[1].crc_ok
    assert got[2].errors == []                              # 后续包正常


# ---- USB9：no_eop 注入 → no_eop；后续包正常恢复 -----------------------------

def test_usb9_missing_eop_and_recovery():
    pkts = [
        {"type": "handshake", "pid": "NAK", "no_eop": True},   # 末位 K → 缺 SE0 可检
        {"type": "token", "pid": "IN", "addr": 1, "endp": 1},
        {"type": "handshake", "pid": "ACK"},
    ]
    evs = run_usb11(encode_usb11(pkts))
    got = packets_of(evs)
    assert got[0].errors == ["no_eop"] and got[0].pid == "NAK"
    assert got[1].errors == [] and (got[1].addr, got[1].endp) == (1, 1)
    assert got[2].errors == []                                  # 恢复点 = 下一 SYNC
    assert not any(e.kind == "usb11.warn" for e in evs)


# ---- USB10：采集尾截断（token 域中段 / data 负载中段）----------------------

def _cut(wave, t_end: float):
    from decodehub.shared import DigitalWave

    m = wave.edges_t < t_end
    return DigitalWave(channels=wave.channels, initial=wave.initial,
                       t_start=wave.t_start, edges_t=wave.edges_t[m],
                       edges_levels=wave.edges_levels[m], t_end=t_end)


def test_usb10_capture_tail_truncation():
    bt = 1.0 / 12e6
    pkts = [{"type": "token", "pid": "IN", "addr": 3, "endp": 1},
            {"type": "data", "data": [1, 2, 3, 4, 5, 6, 7, 8]}]
    # 截在 token 域中段（SYNC 8 + 8 位 PID + 4 位域处）→ 仅一条 warn
    evs = run_usb11(_cut(encode_usb11(pkts), bt * 16))
    assert len(evs) == 1 and evs[0].kind == "usb11.warn"
    assert evs[0].errors == ["truncated"]
    # 截在 data 负载中段 → token 完整；data 残包诚实标注（完整字节保留）
    evs = run_usb11(_cut(encode_usb11(pkts), bt * 80))
    assert evs[0].kind == "usb11.token" and evs[0].errors == []
    d = evs[1]
    assert d.kind == "usb11.data" and "truncated" in d.errors and d.crc_ok is False
    assert list(bytes(d.data_bytes))[:2] == [1, 2]


# ---- USB11：模拟路径（analogify + SlicerNode 双通道切片）-------------------

def test_usb11_sliced_analog_path():
    from decodehub.decode.nodes.slicer import SlicerNode
    from decodehub.decode.synth import analogify

    pkts = [
        {"type": "token", "pid": "SETUP", "addr": 0x05, "endp": 0},
        {"type": "data", "data": [0xDE, 0xAD, 0xBE, 0xEF]},
        {"type": "handshake", "pid": "ACK"},
    ]
    digital = encode_usb11(pkts)
    fs = 192_000_000                              # 16× 过采样（12 Mbps）
    channels = [analogify(digital, name, fs=fs, v_low=0.0, v_high=3.3,
                          rise_s=4e-9, noise_sigma=0.02, seed=7)
                for name in ("D+", "D-")]
    sliced = SlicerNode().run({"in": channels},
                              {"threshold": None, "hysteresis": None,
                               "names": []})["out"]
    evs = run_usb11(sliced)
    got = packets_of(evs)
    assert len(got) == 3 and all(not e.errors for e in got)
    assert (got[0].pid, got[0].addr) == ("SETUP", 0x05)
    assert bytes(got[1].data_bytes) == bytes([0xDE, 0xAD, 0xBE, 0xEF])
    assert got[2].pid == "ACK"
