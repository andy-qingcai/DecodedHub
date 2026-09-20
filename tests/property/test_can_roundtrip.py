"""CAN 往返属性测试（矩阵 CA 随机轴，docs/60-testing.md）。"""

import random

from decodehub.decode.protocols.can.decode import CanDecodeNode
from decodehub.decode.protocols.can.encode import encode_can


def _params(**overrides):
    params = {name: decl.default for name, decl in CanDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_can(wave, **overrides):
    return CanDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def frames(events):
    return [e for e in events if e.kind == "can.frame"]


def _random_frames(rng: random.Random, n: int) -> list[dict]:
    out = []
    for _ in range(n):
        ext = rng.random() < 0.4
        remote = rng.random() < 0.25
        dlc = rng.randint(0, 8)
        data = [rng.choice([0x00, 0xFF, rng.getrandbits(8), rng.getrandbits(8)])
                for _ in range(0 if remote else dlc)]
        ident = rng.choice([0x000, 0x7FF if not ext else 0x1FFFFFFF,
                            rng.getrandbits(29 if ext else 11)])
        out.append({"id": ident, "ext": ext, "remote": remote,
                    "dlc": dlc, "data": data})
    return out


def test_ca_random_frame_matrix_roundtrip():
    """decode(encode(x)) == x：std/ext × 数据/远程 × 边界 ID × 填充密集数据，
    帧间隔 0/1/5 位额外空闲 × 发端钟差 ±2% 容差（docs/60 矩阵 CA10）。"""
    idles = (0, 1, 5)
    for seed, drift in ((1, 0), (2, 20000), (3, -15000)):
        rng = random.Random(seed)
        pkts = _random_frames(rng, 15)
        wave = encode_can(pkts, baud=500e3, idle_bits=idles[seed % 3],
                          drift_ppm=drift)
        evs = run_can(wave)
        frs = frames(evs)
        assert len(frs) == len(pkts)
        for f, p in zip(frs, pkts):
            assert (f.fmt, f.identifier, f.remote, f.dlc) == \
                (("ext" if p["ext"] else "std"), p["id"], p["remote"], p["dlc"])
            assert f.data_bytes == p["data"]
            assert f.acked and f.crc_ok and not f.errors
        assert all(e.kind != "can.warn" for e in evs)


def test_ca_baud_matrix_is_transparent():
    pkts = [{"id": 0x001, "dlc": 1, "data": [0x81]},
            {"id": 0x1ACBDE12, "ext": True, "dlc": 2, "data": [0x00, 0xFF]}]
    for baud in (50e3, 125e3, 500e3, 1e6):
        frs = frames(run_can(encode_can(pkts, baud=baud), baud=baud))
        assert [f.identifier for f in frs] == [0x001, 0x1ACBDE12]
        assert all(not f.errors for f in frs)


def test_ca_mixed_error_injections_never_stop_the_stream():
    rng = random.Random(11)
    pkts = [
        {"id": 0x2A3, "dlc": 4, "data": [0x00, 0x00, 0x00, 0x00], "stuff_error": True},
        {"id": 0x20, "dlc": 1, "data": [0xFF], "crc_error": True},
        {"id": 0x30, "dlc": 1, "data": [0x55], "acked": False},
        {"id": 0x40, "fdf": True, "brs": True, "dlc": 9,
         "data": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]},
        {"id": 0x50, "dlc": 1, "data": [0xAA]},
    ]
    events = run_can(encode_can(pkts, data_baud=2e6))
    frs = frames(events)
    assert [f.identifier for f in frs] == [0x2A3, 0x20, 0x30, 0x40, 0x50]
    assert "stuff" in frs[0].errors and "crc" in frs[1].errors
    assert "no-ack" in frs[2].errors
    assert not frs[3].errors and frs[3].fd and frs[3].data_bytes[0] == 1
    assert not frs[4].errors
    assert all(e.kind == "can.frame" for e in events)   # FD 不再产生告警事件


# ---- CAN FD 随机矩阵（矩阵 CF 随机轴，docs/60-testing.md）----------------

def _random_fd_frames(rng: random.Random, n: int) -> list[dict]:
    out = []
    for _ in range(n):
        ext = rng.random() < 0.4
        dlc = rng.choice([0, 1, 4, 8, 9, 10, 11, 12, 13, 14, 15])
        plen = {9: 12, 10: 16, 11: 20, 12: 24, 13: 32, 14: 48, 15: 64}.get(dlc, dlc)
        data = [rng.choice([0x00, 0xFF, rng.getrandbits(8), rng.getrandbits(8)])
                for _ in range(plen)]
        ident = rng.choice([0x000, 0x7FF if not ext else 0x1FFFFFFF,
                            rng.getrandbits(29 if ext else 11)])
        out.append({"id": ident, "ext": ext, "fdf": True,
                    "brs": rng.random() < 0.6, "esi": rng.random() < 0.2,
                    "dlc": dlc, "data": data})
    return out


def test_cf_random_fd_matrix_roundtrip():
    """decode(encode(x)) == x：FD std/ext × BRS/ESI × DLC 0–15（含 CRC17/21
    两侧）× 填充密集数据 × idle 0/1/5 × 钟差 ±2% × 仲裁/数据速率 4 倍差。"""
    for seed, drift, idle in ((7, 0, 0), (8, 20000, 1), (9, -15000, 5)):
        rng = random.Random(seed)
        pkts = _random_fd_frames(rng, 12)
        wave = encode_can(pkts, baud=500e3, data_baud=2e6,
                          idle_bits=idle, drift_ppm=drift)
        evs = run_can(wave, baud=500e3, data_baud=2e6)
        frs = frames(evs)
        assert len(frs) == len(pkts)
        for f, p in zip(frs, pkts):
            assert (f.fmt, f.identifier, f.fd, f.brs, f.esi, f.dlc) == \
                (("ext" if p["ext"] else "std"), p["id"], True,
                 p["brs"], p["esi"], p["dlc"])
            assert f.data_bytes == p["data"]
            assert f.acked and f.crc_ok and not f.errors
        assert all(e.kind != "can.warn" for e in evs)
