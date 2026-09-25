"""WS2812 解码器单元测试：手写锚点（不经 encode.py）、判决阈值/死区语义、
复位边界、通道选择、编解码契约错误（fail fast）、事件发布 schema。"""

import pytest

from decodehub.decode.protocols.ws2812.decode import Ws2812DecodeNode
from decodehub.decode.protocols.ws2812.encode import encode_ws2812
from decodehub.decode.protocols.ws2812.events import Ws2812Event
from decodehub.shared import DigitalWave

T0H, T1H, BIT = 0.35e-6, 0.7e-6, 1.25e-6


def _params(**overrides):
    params = {name: decl.default for name, decl in Ws2812DecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_ws2812(wave, **overrides):
    return Ws2812DecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _manual_wave(bits: str, *, t0h=T0H, t1h=T1H, bit=BIT,
                 lead=2e-6, tail=60e-6, t_end=None):
    """手写逐沿波形（独立锚点：不依赖 encode.py 自证）。"""
    segs: list[tuple[float, int]] = []
    t = lead
    for c in bits:
        th = t1h if c == "1" else t0h
        segs.append((t, 1))
        segs.append((t + th, 0))
        t += bit
    return DigitalWave.from_segments(["DIN"], 0, segs,
                                     t_end=t_end if t_end is not None else t + tail)


def _pixels(evs):
    return [e for e in evs if e.kind == "ws2812.pixel"]


class TestHandcraftedAnchor:
    def test_single_pixel_grb_layout(self):
        """手写 GRB 单像素 (0x55,0xAA,0x33)：字节序/MSB 位序/复位不依赖编码器自证。"""
        wire = f"{0xAA:08b}{0x55:08b}{0x33:08b}"  # G,R,B，MSB 先行
        evs = run_ws2812(_manual_wave(wire))
        px = _pixels(evs)
        assert len(px) == 1
        assert (px[0].r, px[0].g, px[0].b, px[0].w) == (0x55, 0xAA, 0x33, None)
        assert px[0].value == 0xAA5533 and px[0].bits == 24 and px[0].index == 0
        assert not px[0].errors and px[0].ann_class == "data"
        resets = [e for e in evs if e.kind == "ws2812.reset"]
        assert len(resets) == 1 and resets[0].ann_class == "stop"
        assert px[0].t_end <= resets[0].t_start

    def test_order_is_a_pure_remap(self):
        """同一波形按 rgb 解读：wire 拼值不变，仅字节→分量映射重排。"""
        wire = f"{0xAA:08b}{0x55:08b}{0x33:08b}"
        px = _pixels(run_ws2812(_manual_wave(wire), order="rgb"))[0]
        assert (px.r, px.g, px.b) == (0xAA, 0x55, 0x33)
        assert px.value == 0xAA5533  # 线上拼值与字节序无关

    def test_32bit_pixel_w_channel(self):
        """手写 GRBW 32 位：第 4 字节入 w。"""
        wire = f"{0x11:08b}{0x22:08b}{0x33:08b}{0xC4:08b}"
        px = _pixels(run_ws2812(_manual_wave(wire), bits_per_pixel=32))[0]
        assert (px.r, px.g, px.b, px.w) == (0x22, 0x11, 0x33, 0xC4)
        assert px.bits == 32 and px.value == 0x112233C4


class TestBitDecision:
    def test_exact_threshold_is_one_and_ambiguous(self):
        """高宽恰等阈值 → 判 1（≥）且落在死区 → ambiguous_bit；组不足 → truncated。"""
        evs = run_ws2812(_manual_wave("0", t0h=0.525e-6, t1h=0.7e-6),
                         threshold_s=0.525e-6)
        px = _pixels(evs)[0]
        assert px.errors == ["ambiguous_bit", "truncated"]
        assert px.value == 1 and px.ann_class == "err"

    def test_dead_zone_zero_disables_ambiguity(self):
        """dead_zone_s=0：离阈值 25ns 的 0.5µs 脉冲干净判 0，不标模糊。"""
        evs = run_ws2812(_manual_wave("0", t0h=0.5e-6, t1h=0.7e-6),
                         threshold_s=0.525e-6, dead_zone_s=0)
        px = _pixels(evs)[0]
        assert px.errors == ["truncated"] and px.value == 0

    def test_threshold_override(self):
        """显式阈值改变判决：0.45µs 脉冲缺省判 0、阈值 0.4µs 时判 1。"""
        assert _pixels(run_ws2812(_manual_wave("0", t0h=0.45e-6)))[0].value == 0
        px = _pixels(run_ws2812(_manual_wave("0", t0h=0.45e-6),
                                threshold_s=0.4e-6, dead_zone_s=0))[0]
        assert px.value == 1 and px.errors == ["truncated"]

    def test_truncated_partial_value(self):
        """7 位部分组：value 保留已收部分值（0b1011001=89），缺失字节补 0。"""
        px = _pixels(run_ws2812(_manual_wave("1011001")))[0]
        assert px.value == 89 and "truncated" in px.errors
        assert (px.r, px.g, px.b) == (0, 0, 0)  # 无完整字节

    def test_capture_end_high_frozen_extrapolation(self):
        """采集中止在高电平：最后一位按冻结外推以 (t_end−上升沿) 判宽，标 truncated。"""
        full = _manual_wave("1" * 25, tail=0)
        wave = DigitalWave(channels=full.channels, initial=full.initial,
                           t_start=full.t_start, edges_t=full.edges_t[:-1],
                           edges_levels=full.edges_levels[:-1],
                           t_end=full.edges_t[-1] + 0.7e-6)  # 悬挂高 0.7µs ≥ 阈值
        px = _pixels(run_ws2812(wave))
        assert len(px) == 2
        assert px[0].value == 0xFFFFFF and not px[0].errors
        assert px[1].value == 1 and "truncated" in px[1].errors


class TestResetBoundary:
    def _extend(self, wave, extra):
        return DigitalWave(channels=wave.channels, initial=wave.initial,
                           t_start=wave.t_start, edges_t=wave.edges_t,
                           edges_levels=wave.edges_levels,
                           t_end=wave.t_end + extra)

    def test_reset_s_threshold_is_inclusive(self):
        """链尾低电平 ≥ reset_s（含等号）才判复位：+45µs 不算、+50µs 算。"""
        wave = encode_ws2812([(1, 2, 3)], reset=False)  # 尾部低 ≈0.9µs
        assert not [e for e in run_ws2812(self._extend(wave, 45e-6))
                    if e.kind == "ws2812.reset"]
        resets = [e for e in run_ws2812(self._extend(wave, 50e-6))
                  if e.kind == "ws2812.reset"]
        assert len(resets) == 1
        assert resets[0].t_start == wave.edges_t[-1]  # 低电平起点 = 最后下降沿

    def test_leading_low_is_idle_not_reset(self):
        """链首长低电平是空闲：不产 reset 事件（复位只标注位活动之后的分界）。"""
        evs = run_ws2812(_manual_wave("101100100101101010110100", lead=80e-6))
        assert len(_pixels(evs)) == 1
        assert len([e for e in evs if e.kind == "ws2812.reset"]) == 1  # 仅链尾


class TestChannelSelection:
    def test_din_selected_by_name_in_multi_channel_wave(self):
        """多通道波形按 din 参数选线；选无跳变线得空、选不存在线 fail fast。"""
        inner = encode_ws2812([(0x12, 0x34, 0x56)])
        segs = [(float(t), int(lv) | 0b10)          # bit1 = 常高 X 通道
                for t, lv in zip(inner.edges_t, inner.edges_levels)]
        wave = DigitalWave.from_segments(["DIN", "X"], 0b10, segs,
                                         t_end=inner.t_end)
        px = _pixels(run_ws2812(wave, din="DIN"))
        assert len(px) == 1 and px[0].value == 0x341256
        assert run_ws2812(wave, din="X") == []      # 常高线无跳变 → 无事件
        with pytest.raises(ValueError, match="通道"):
            run_ws2812(wave, din="NOPE")


class TestContractErrors:
    """契约/配置错误 fail fast（ADR-004：raise 只留给配置错误）。"""

    def test_decoder_param_contract(self):
        wave = encode_ws2812([(0, 0, 0)])
        with pytest.raises(ValueError, match="bits_per_pixel"):
            run_ws2812(wave, bits_per_pixel=20)
        with pytest.raises(ValueError, match="order"):
            run_ws2812(wave, order="bgr")

    @pytest.mark.parametrize("kwargs", [
        dict(order="bgr"),
        dict(bits_per_pixel=16),
        dict(t0h_s=0),
        dict(t1h_s=-1e-6),
        dict(t_low=0.7e-6),                    # 位周期 ≤ 最高脉宽
        dict(jitter_s=-1e-6),
        dict(jitter_s=0.6e-6),                 # 下降沿越过下一位上升沿
    ])
    def test_encoder_contract(self, kwargs):
        with pytest.raises(ValueError):
            encode_ws2812([(1, 2, 3)], **kwargs)

    def test_encoder_pixel_shape(self):
        with pytest.raises(ValueError, match="24 位像素"):
            encode_ws2812([(1, 2, 3, 4)], bits_per_pixel=24)   # 24 位无 W
        with pytest.raises(ValueError, match="32 位像素"):
            encode_ws2812([(1, 2)], bits_per_pixel=32)
        with pytest.raises(ValueError, match="0–255"):
            encode_ws2812([(1, 2, 256)])
        with pytest.raises(ValueError):
            encode_ws2812([(1, 2, -1)])
        assert encode_ws2812([]).n_edges == 0                  # 空链合法
        assert encode_ws2812([], reset=True).t_end == 1.25e-6

    def test_event_schema_publication(self):
        """事件 dataclass 扩展字段即发布契约：to_dict 全字段可序列化。"""
        ev = Ws2812Event("ws2812.pixel", 0.0, 1.25e-6, "#0 FF00AA",
                         index=0, r=0xFF, g=0, b=0xAA, w=None, bits=24,
                         value=0xFF00AA)
        d = ev.to_dict()
        for key in ("index", "r", "g", "b", "w", "bits", "value"):
            assert key in d
