"""LIN 往返属性测试（矩阵 L1–L11，docs/60-testing.md）。

核心不变量：decode(encode((pid, data), cfg), cfg) == (pid, data, checksum)
（含扰动容差与错误注入）；事件全局时间有序；信号缺陷全部事件化不中断。
"""

import random

import pytest

from decodehub.decode.protocols.lin.decode import (
    LinDecodeNode, checksum_of, pid_of,
)
from decodehub.decode.protocols.lin.encode import encode_lin, encode_lin_frames

SEED = 20260926
DIAG_IDS = (0x3C, 0x3D, 0x3E, 0x3F)


def _params(**overrides):
    params = {name: decl.default for name, decl in LinDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_lin(wave, **overrides):
    params = _params(**overrides)
    if not params["lin"]:
        params["lin"] = wave.channels[0]
    return LinDecodeNode().run({"in": wave}, params)["out"]


def frames_of(events):
    return [e for e in events if e.kind == "lin.frame"]


def breaks_of(events):
    return [e for e in events if e.kind == "lin.break"]


def _consistent_mode(rng: random.Random, fid: int) -> str:
    """显式校验和模式须与 auto 解析一致，才能与 auto 帧混在同一波形里。"""
    diag = fid in DIAG_IDS
    return rng.choice(["auto", "classic" if diag else "enhanced"])


def _special_byte(rng):
    return rng.choice([0x00, 0x01, 0x55, 0xAA, 0x7F, 0x80, 0xFE, 0xFF])


class TestLinRoundTrip:
    def test_l1_baud_matrix(self):
        rng = random.Random(SEED)
        for baud in (9600, 10400, 19200, 115200):
            fid = rng.randrange(64)
            data = bytes(_special_byte(rng) for _ in range(4))
            wave = encode_lin(fid, data, checksum="auto", baud=baud)
            events = run_lin(wave, baud=baud)
            frs = frames_of(events)
            assert len(breaks_of(events)) == 1 and len(frs) == 1, f"baud={baud}"
            f = frs[0]
            assert f.id == fid and f.data == data and not f.errors, f"baud={baud}"
            assert f.parity_ok and f.checksum_ok and f.pid == pid_of(fid)

    def test_l2_checksum_modes_and_auto_resolution(self):
        for mode in ("classic", "enhanced", "auto"):
            for fid, want_enh in ((0x01, True), (0x3C, False), (0x3D, False),
                                  (0x3F, False), (0x20, True)):
                if mode != "auto":
                    want_enh = mode == "enhanced"
                wave = encode_lin(fid, b"\x11\x22", checksum=mode, baud=19200)
                f = frames_of(run_lin(wave, checksum=mode))[0]
                assert f.id == fid and f.data == b"\x11\x22"
                assert f.enhanced is want_enh, (mode, hex(fid))
                assert f.checksum_ok and not f.errors
                assert f.checksum == checksum_of(pid_of(fid), b"\x11\x22",
                                                 enhanced=want_enh)

    def test_l3_data_length_1_to_8(self):
        rng = random.Random(SEED + 1)
        for n in range(1, 9):
            fid = rng.randrange(64)
            data = bytes(_special_byte(rng) for _ in range(n))
            wave = encode_lin(fid, data, checksum="auto", baud=19200)
            f = frames_of(run_lin(wave))[0]
            assert f.id == fid and f.data == data and not f.errors, f"len={n}"
            assert f.label.endswith(" ".join(f"{b:02X}" for b in data))

    def test_l4_diagnostic_frames(self):
        # 诊断帧 PID 锚定：0x3C→0x3C、0x3D→0x7D；auto 模式下恒 classic
        for fid, want_pid in ((0x3C, 0x3C), (0x3D, 0x7D)):
            data = bytes([0xFF] * 8) if fid == 0x3C else b"\x7F\x00"
            wave = encode_lin(fid, data, checksum="auto", baud=19200)
            f = frames_of(run_lin(wave))[0]
            assert f.pid == want_pid and f.id == fid
            assert f.enhanced is False
            assert f.checksum == checksum_of(want_pid, data, enhanced=False)
            assert f.checksum_ok and not f.errors

    def test_l5_random_matrix(self):
        rng = random.Random(SEED + 2)
        for trial in range(40):
            fid = rng.randrange(64)
            data = bytes(_special_byte(rng) if rng.random() < 0.4 else rng.randrange(256)
                         for _ in range(rng.randint(1, 8)))
            mode = _consistent_mode(rng, fid)
            baud = rng.choice([9600, 19200, 115200])
            wave = encode_lin(fid, data, checksum=mode, baud=baud,
                              idle_bits=rng.choice([0.0, 2.0, 5.0]))
            events = run_lin(wave, baud=baud)
            frs = frames_of(events)
            assert len(frs) == 1 and len(breaks_of(events)) == 1, f"trial={trial}"
            f = frs[0]
            assert f.id == fid and f.data == data and not f.errors, f"trial={trial}"
            assert f.parity_ok and f.checksum_ok
            assert [e.t_start for e in events] == sorted(e.t_start for e in events)
            for ev in events:  # 事件发布契约：to_dict 过 schema 校验
                assert ev.to_dict()["kind"] == ev.kind

    def test_l6_jitter_drift_tolerance(self):
        rng = random.Random(SEED + 3)
        data = bytes(_special_byte(rng) for _ in range(6))
        for jitter, drift in ((0.05, 0.0), (0.15, 0.0), (0.0, 20000.0),
                              (0.1, 20000.0), (0.0, -20000.0)):
            wave = encode_lin(0x2A, data, checksum="enhanced", baud=19200,
                              jitter_ui=jitter, drift_ppm=drift,
                              seed=rng.randrange(1 << 30))
            f = frames_of(run_lin(wave))[0]
            assert f.data == data and not f.errors, f"jitter={jitter}, drift={drift}"

    def test_l7_parity_error_injection(self):
        wave = encode_lin(0x15, b"\x01\x02", checksum="classic",
                          parity_error=True, baud=19200)
        events = run_lin(wave, checksum="classic")
        f = frames_of(events)[0]
        assert f.id == 0x15 and f.data == b"\x01\x02"   # 数值照常解出
        assert "parity" in f.errors and not f.parity_ok
        assert f.checksum_ok                             # classic 模式下缺陷隔离

    def test_l8_checksum_error_injection(self):
        wave = encode_lin(0x16, b"\x03\x04", checksum="enhanced",
                          checksum_error=True, baud=19200)
        f = frames_of(run_lin(wave, checksum="enhanced"))[0]
        assert f.id == 0x16 and f.data == b"\x03\x04"
        assert "checksum" in f.errors and not f.checksum_ok
        assert f.parity_ok

    def test_l9_short_break_threshold_gate_and_resync(self):
        # 短 break（8 位 < 阈值 11）不构成帧头：无 break/frame 事件
        wave = encode_lin(0x20, b"\xAA", break_bits=8, baud=19200)
        assert run_lin(wave) == []
        # 混合序列（帧间空闲 16 位 > 响应空间，坏帧头不并入前帧）：
        # 好帧 + 短 break 帧 + 好帧 → 两帧解出、中间帧整体跳过（重同步）
        frames = [
            {"pid": 0x21, "data": b"\x01", "checksum": "classic"},
            {"pid": 0x22, "data": b"\x02", "checksum": "classic", "break_bits": 8},
            {"pid": 0x23, "data": b"\x03", "checksum": "classic"},
        ]
        events = run_lin(encode_lin_frames(frames, baud=19200, idle_bits=16.0),
                         checksum="classic")
        frs = frames_of(events)
        assert [f.id for f in frs] == [0x21, 0x23]
        assert all(not f.errors for f in frs)
        assert len(breaks_of(events)) == 2

    def test_l10_mixed_error_sequence_recover(self):
        frames = [
            {"pid": 0x30, "data": b"\xDE\xAD", "checksum": "classic"},
            {"pid": 0x31, "data": b"\xBE\xEF", "checksum": "classic",
             "parity_error": True},
            {"pid": 0x32, "data": b"\x00\xFF", "checksum": "classic",
             "checksum_error": True},
            {"pid": 0x33, "data": b"\x55\xAA\x01", "checksum": "classic"},
        ]
        events = run_lin(encode_lin_frames(frames, baud=19200), checksum="classic")
        frs = frames_of(events)
        assert [f.id for f in frs] == [0x30, 0x31, 0x32, 0x33]
        assert frs[0].errors == [] and frs[3].errors == []
        assert frs[1].errors == ["parity"] and frs[2].errors == ["checksum"]
        assert len(breaks_of(events)) == 4
        assert [e.t_start for e in events] == sorted(e.t_start for e in events)

    def test_l11_analog_path(self):
        from decodehub.decode.nodes.slicer import SlicerNode
        from decodehub.decode.synth import analogify

        data = bytes([0x81, 0x00, 0x7F, 0xFF, 0x55, 0xAA, 0x01, 0x3C])
        digital = encode_lin(0x3E, data, checksum="auto", baud=9600)
        fs_hz = 1_000_000  # ≈52 samples/bit @9600
        ch = analogify(digital, "LIN", fs=fs_hz, v_low=0.0, v_high=12.0,
                       rise_s=2e-6, noise_sigma=0.05, seed=7)
        sliced = SlicerNode().run(
            {"in": [ch]},
            {"threshold": None, "hysteresis": None, "names": []},
        )["out"]
        f = frames_of(run_lin(sliced, baud=9600))[0]
        assert f.id == 0x3E and f.data == data and not f.errors

    def test_l12_inverted_line(self):
        data = b"\x0F\xF0"
        wave = encode_lin(0x25, data, checksum="enhanced", invert=True, baud=19200)
        # 未声明反相 → 无法解出（break 门槛反相后失配，诚实拒绝）
        assert frames_of(run_lin(wave)) == []
        f = frames_of(run_lin(wave, invert=True))[0]
        assert f.id == 0x25 and f.data == data and not f.errors
