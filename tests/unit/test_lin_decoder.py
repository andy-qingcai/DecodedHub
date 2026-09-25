"""LIN 解码器单元测试：独立锚定向（不经 encode.py 自证）、错误恢复、契约。"""

import pytest

from decodehub.decode.protocols.lin.decode import (
    LinDecodeNode, checksum_of, pid_of,
)
from decodehub.decode.protocols.lin.encode import encode_lin, encode_lin_frames
from decodehub.decode.protocols.lin.events import LinEvent
from decodehub.decode.presentation import presentation_of


def run_lin(wave, **overrides):
    params = {n: d.default for n, d in LinDecodeNode.PARAMS.items()}
    params.update(overrides)
    if not params["lin"]:
        params["lin"] = wave.channels[0]
    return LinDecodeNode().run({"in": wave}, params)["out"]


def frames_of(events):
    return [e for e in events if e.kind == "lin.frame"]


class TestAnchors:
    """PID / 校验和独立锚定向（LIN 规范示例，不依赖编码器）。"""

    @pytest.mark.parametrize("fid,want", [
        (0x00, 0x80),   # P0=0, P1=1
        (0x11, 0x11),   # P0=0, P1=0
        (0x3C, 0x3C),   # 诊断帧 1（主请求）：P0=0, P1=0
        (0x3D, 0x7D),   # 诊断帧 2：P0=1, P1=0
        (0x3F, 0xBF),   # P0=0, P1=1
        (0x20, 0x20),   # P0=0, P1=0（b5=1 不参与 P0）
    ])
    def test_pid_parity_bits(self, fid, want):
        assert pid_of(fid) == want

    def test_checksum_spec_example_classic(self):
        # LIN 规范 256 反码和示例：0x4A+0x55+0x93 = 0x132 → 回卷 0x33 → ~0x33
        assert checksum_of(0x00, bytes([0x4A, 0x55, 0x93]), enhanced=False) == 0xCC

    def test_checksum_enhanced_hand_fold(self):
        # 0x4A+0x55+0x93+PID 0xC6 = 0x1F8 → 回卷 0xF9 → ~0xF9
        assert checksum_of(0xC6, bytes([0x4A, 0x55, 0x93]), enhanced=True) == 0x06

    def test_checksum_carry_wrap_all_ff(self):
        # 8×0xFF：2040 → 248+7 = 255 → ~255 = 0x00（进位多轮回卷）
        assert checksum_of(0x00, b"\xFF" * 8, enhanced=False) == 0x00


class TestDecodePolicy:
    def test_break_threshold_boundary(self):
        data = b"\x5A"
        ok13 = frames_of(run_lin(encode_lin(0x10, data, break_bits=13),
                                 break_bits=13))
        assert [f.data for f in ok13] == [data] and not ok13[0].errors
        # 阈值 14 > 编码 break 13 → 不识别帧头（门槛生效）
        assert frames_of(run_lin(encode_lin(0x10, data, break_bits=13),
                                 break_bits=14)) == []
        ok14 = frames_of(run_lin(encode_lin(0x10, data, break_bits=14),
                                 break_bits=14))
        assert [f.data for f in ok14] == [data]

    def test_sync_byte_error_warns_and_resyncs(self):
        wave = encode_lin_frames([
            {"pid": 0x21, "data": b"\x01", "sync_byte": 0xAA},
            {"pid": 0x22, "data": b"\x02"},
        ])
        events = run_lin(wave)
        warns = [e for e in events if e.kind == "lin.warn"]
        frs = frames_of(events)
        assert len(warns) == 1 and warns[0].errors == ["sync"]
        assert [f.id for f in frs] == [0x22] and not frs[0].errors
        assert len([e for e in events if e.kind == "lin.break"]) == 2

    def test_truncated_mid_data_is_event_not_exception(self):
        from decodehub.shared import DigitalWave

        wave = encode_lin(0x33, b"\x11\x22\x33", baud=19200)
        te = 0.5 * wave.t_end
        m = wave.edges_t < te
        cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                          t_start=wave.t_start, edges_t=wave.edges_t[m],
                          edges_levels=wave.edges_levels[m], t_end=te)
        events = run_lin(cut)
        assert events
        assert any("truncated" in e.errors for e in events
                   if e.kind in ("lin.frame", "lin.warn"))

    def test_unknown_channel_is_config_error(self):
        wave = encode_lin(0x10, b"\x01")
        with pytest.raises(ValueError, match="通道"):
            run_lin(wave, lin="NOSUCH")

    def test_encoder_rejects_bad_data_length(self):
        with pytest.raises(ValueError, match="1–8"):
            encode_lin(0x10, b"")
        with pytest.raises(ValueError, match="1–8"):
            encode_lin(0x10, bytes(9))

    def test_break_bits_param_bounds(self):
        decl = LinDecodeNode.PARAMS["break_bits"]
        with pytest.raises(Exception, match="校验失败"):
            decl.coerce(9, "n")
        assert decl.coerce(11, "n") == 11


class TestPresentationContract:
    def test_kind_family_and_csv_columns(self):
        p = presentation_of("lin.frame")
        assert p is not None and p.protocol == "lin"
        assert p.kind_cn["lin.frame"] == "LIN"
        assert presentation_of("lin.break").protocol == "lin"
        names = [name for name, _fn in p.csv_columns]
        assert names == ["lin_id", "lin_pid", "lin_parity", "lin_data",
                         "lin_enhanced"]
        assert p.preview_kinds == ("lin.frame",)

    def test_event_to_dict_passes_schema(self):
        wave = encode_lin(0x12, b"\x01\x02", checksum="classic")
        for ev in run_lin(wave, checksum="classic"):
            d = ev.to_dict()
            assert d["kind"] in ("lin.frame", "lin.break")
        f = frames_of(run_lin(wave, checksum="classic"))[0]
        assert isinstance(f, LinEvent)
        assert f.pid == pid_of(0x12) and f.id == 0x12
        assert f.data == b"\x01\x02" and f.checksum_ok and f.parity_ok

    def test_payload_extractor(self):
        from decodehub.decode.protocols.lin.payload import _payload

        ev = LinEvent("lin.frame", 0.0, 1e-4, "x", data=b"\xDE\xAD")
        assert _payload(ev) == b"\xDE\xAD"
        assert _payload(LinEvent("lin.break", 0.0, 1e-4, "BREAK")) is None
