"""SENT 往返属性测试（矩阵 SE1–SE10，docs/60-testing.md）。

核心不变量：decode(encode((status, data24), cfg+扰动), cfg) == (status, data24)
（含扰动容差）；错误注入只产错误字段、不中断后续帧（ADR-004）。
"""

import random

import pytest

from decodehub.decode.nodes.slicer import SlicerNode
from decodehub.decode.protocols.sent.decode import SentDecodeNode
from decodehub.decode.protocols.sent.encode import encode_sent, encode_sent_frames
from decodehub.decode.synth import analogify
from decodehub.shared import DigitalWave

SEED = 20260926
TICK = 3e-6
BOUNDS = (0x000000, 0xFFFFFF, 0x555555, 0xAAAAAA)


def _run_sent(wave, **params):
    """DigitalWave → SENT 解码事件（直达节点，图路径由集成测试覆盖）。"""
    decl = SentDecodeNode.PARAMS
    norm = {k: (p.coerce(params[k]) if k in params else p.default)
            for k, p in decl.items()}
    if "sent" not in params:
        norm["sent"] = wave.channels[0]
    return SentDecodeNode().run({"in": wave}, norm)["out"]


def _frames(events):
    """全部帧事件的 (status, data)——含带错误字段的帧（数值照常解出）。"""
    return [(e.status, e.data) for e in events if e.kind == "sent.frame"]


def _clean_frames(events):
    return [(e.status, e.data) for e in events
            if e.kind == "sent.frame" and not e.errors]


def _warns(events):
    return [(e.label, list(e.errors)) for e in events if e.kind == "sent.warn"]


class TestSentRoundTrip:
    def test_se1_tick_matrix(self):
        """tick 档矩阵 × 边界数据：解码零误差、零告警（tick 速率透明）。"""
        rng = random.Random(SEED)
        for tick in (1.5e-6, 3e-6, 10e-6):
            frames = [(rng.randrange(16), rng.choice(BOUNDS)) for _ in range(6)]
            events = _run_sent(encode_sent_frames(frames, tick_s=tick), tick_s=tick)
            assert _frames(events) == frames, f"tick={tick}"
            assert not _warns(events)
            assert not any(e.errors for e in events)

    def test_se2_boundary_status_sweep(self):
        """数据边界 0x000000/0xFFFFFF/0x555555/0xAAAAAA × status 0–15 全扫。"""
        frames = [(s, d) for d in BOUNDS for s in range(16)]
        events = _run_sent(encode_sent_frames(frames))
        assert _frames(events) == frames
        assert not any(e.errors for e in events)

    def test_se3_random_frames_ordered(self):
        """随机数据（固定种子，边界值混入）×40：零误差；事件全局时间有序。"""
        rng = random.Random(SEED + 1)
        frames = [(rng.randrange(16),
                   rng.choice(BOUNDS) if rng.random() < 0.4 else rng.randrange(1 << 24))
                  for _ in range(40)]
        events = _run_sent(encode_sent_frames(frames, seed=SEED + 2))
        assert _frames(events) == frames
        assert not any(e.errors for e in events)
        starts = [(e.t_start, e.t_end) for e in events]
        assert starts == sorted(starts)

    def test_se4_jitter_drift_tolerance(self):
        """抖动/钟差扫描：sync 逐帧校准吸收发端钟差，容差内零误差。"""
        frames = [(7, 0x123456), (8, 0x654321), (0, 0x0F0F0F)]
        for jitter, drift in ((0.05, 0.0), (0.15, 0.0),
                              (0.0, 500.0), (0.0, 5000.0), (0.1, 5000.0)):
            wave = encode_sent_frames(frames, jitter_ticks=jitter,
                                      drift_ppm=drift, seed=SEED + 3)
            events = _run_sent(wave)
            assert _frames(events) == frames, f"jitter={jitter}, drift={drift}"
            assert not any(e.errors for e in events)

    def test_se5_pause_semantics(self):
        """pause：有/无 × require_pause 有/无——pause 字段与 no_pause 错误码语义。"""
        frames = [(1, 0x111111), (2, 0x222222)]
        # 有 pause：require_pause 开关下都干净，pause=True
        for req in (False, True):
            events = _run_sent(encode_sent_frames(frames, pause=True),
                               require_pause=req)
            assert _frames(events) == frames
            assert all(e.pause for e in events if e.kind == "sent.frame")
            assert not any(e.errors for e in events)
        # 无 pause + 不要求：干净，pause=False
        events = _run_sent(encode_sent_frames(frames, pause=False))
        assert _frames(events) == frames
        assert not any(e.pause for e in events if e.kind == "sent.frame")
        assert not any(e.errors for e in events)
        # 无 pause + 要求：每帧 no_pause 错误字段（数值照常解出）
        events = _run_sent(encode_sent_frames(frames, pause=False),
                           require_pause=True)
        assert _frames(events) == frames
        frame_events = [e for e in events if e.kind == "sent.frame"]
        assert all("no_pause" in e.errors for e in frame_events)

    def test_se6_invalid_interval_recovery(self):
        """间隔改 30 tick → invalid_nibble 帧作废；后续帧重同步恢复。"""
        frames = [(1, 0x112233),
                  {"status": 2, "data": 0x445566, "interval_error": True},
                  (3, 0x778899)]
        events = _run_sent(encode_sent_frames(frames))
        assert any("invalid_nibble" in e.errors for e in events
                   if e.kind == "sent.warn"), _warns(events)
        # 坏帧作废（无 frame 事件），前后帧零误差恢复
        assert _frames(events) == [(1, 0x112233), (3, 0x778899)]
        # 作废帧已解出的 nibble（status+d0+d1，间隔 4=数据 d2 处无效）照常发出
        assert sum(1 for e in events if e.kind == "sent.nibble") == 8 + 3 + 8

    def test_se7_crc_error_isolated(self):
        """CRC 改坏 → crc 错误字段、status/data 照常解出；后续帧不受影响。"""
        frames = [(1, 0x112233),
                  {"status": 2, "data": 0x445566, "crc_error": True},
                  (3, 0x778899)]
        events = _run_sent(encode_sent_frames(frames))
        assert _frames(events) == [(1, 0x112233), (2, 0x445566), (3, 0x778899)]
        bad = [e for e in events if e.kind == "sent.frame" and e.errors]
        assert len(bad) == 1 and bad[0].status == 2
        assert "crc" in bad[0].errors and not bad[0].crc_ok
        assert bad[0].data == 0x445566
        assert all(not e.errors for e in events if e.kind == "sent.frame"
                   and e is not bad[0])

    def test_se8_back_to_back_mixed(self):
        """背靠背 + pause 有无交替：全部解出零误差。"""
        frames = [({"status": s, "data": 0x0A0B0C + s, "pause": s % 2 == 0})
                  for s in range(6)]
        events = _run_sent(encode_sent_frames(frames))
        assert _frames(events) == [(s, 0x0A0B0C + s) for s in range(6)]
        pauses = [e.pause for e in events if e.kind == "sent.frame"]
        assert pauses == [s % 2 == 0 for s in range(6)]
        assert not any(e.errors for e in events)

    def test_se9_analog_slicer_path(self):
        """模拟路径（analogify + slicer）：阈值切割保留下降沿，零误差。"""
        frames = [(4, 0x555555), (11, 0xC3C3C3), (0, 0x000001)]
        digital = encode_sent_frames(frames, pause=True)
        fs = 5_000_000  # 5 MHz ≈ 15 samples/tick（1 tick 低脉冲可分辨）
        ch = analogify(digital, "SENT", fs=fs, v_low=0.0, v_high=5.0,
                       rise_s=0.4e-6, noise_sigma=0.02, seed=7)
        sliced = SlicerNode().run(
            {"in": [ch]},
            {"threshold": None, "hysteresis": None, "names": []},
        )["out"]
        events = _run_sent(sliced)
        assert _frames(events) == frames
        assert not any(e.errors for e in events)

    def test_se10_truncation_mid_frame(self):
        """采集尾截断（第 2 帧数据段中途）：truncated 告警；前序帧完整解出。"""
        frames = [(1, 0x112233), (2, 0x445566), (3, 0x778899)]
        wave = encode_sent_frames(frames)
        et, el = wave.edge_stream("SENT")
        falls = [float(t) for t, lv in zip(et, el) if lv == 0]
        cut = falls[13] + 0.5 * TICK  # 第 2 帧 status/d0/d1 间隔之后、d2 之前
        keep = wave.edges_t < cut
        truncated = DigitalWave(channels=wave.channels, initial=wave.initial,
                                t_start=wave.t_start, edges_t=wave.edges_t[keep],
                                edges_levels=wave.edges_levels[keep], t_end=cut)
        events = _run_sent(truncated)
        assert _frames(events) == [(1, 0x112233)]
        assert any("truncated" in e.errors for e in events
                   if e.kind == "sent.warn")
        # 已解出的 3 个 nibble（status+d0+d1）仍发细粒度事件
        assert sum(1 for e in events if e.kind == "sent.nibble") == 8 + 3
