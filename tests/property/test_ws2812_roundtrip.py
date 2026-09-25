"""WS2812 往返属性测试（矩阵 WS1–WS10，docs/60-testing.md）。

核心不变量：decode(encode(pixels, cfg+扰动), cfg) == pixels（含时序两档、
grb/rgb、24/32 位、边界色、随机数据、错误注入）；模拟探头路径
（analogify 摆率/噪声 → SlicerNode 切片）与数字路径像素一致。
"""

import random

from decodehub.decode.nodes.slicer import SlicerNode
from decodehub.decode.protocols.ws2812.decode import Ws2812DecodeNode
from decodehub.decode.protocols.ws2812.encode import encode_ws2812
from decodehub.shared import DigitalWave

SEED = 20260926

# 时序两档：800kHz 族（WS2812/WS2812B 缺省）与 400kHz 低速档（WS2811）
FAMILIES = {
    "800khz": dict(t0h_s=0.35e-6, t1h_s=0.7e-6, t_low=1.25e-6),
    "400khz": dict(t0h_s=1.25e-6, t1h_s=2.5e-6, t_low=3.75e-6),
}

BOUNDARY = [(0, 0, 0), (255, 255, 255), (0x55, 0xAA, 0x55)]


def _params(**overrides):
    params = {name: decl.default for name, decl in Ws2812DecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_ws2812(wave, **overrides):
    return Ws2812DecodeNode().run({"in": wave}, _params(**overrides))["out"]


def _rgb(evs):
    """像素事件 → (r,g,b,w) 列表（24 位 w=None）。"""
    return [(e.r, e.g, e.b, e.w) for e in evs if e.kind == "ws2812.pixel"]


def _norm(px, bpp):
    """编码输入像素 → 期望 (r,g,b,w)（32 位缺省 w=0）。"""
    if bpp == 24:
        r, g, b = px
        return (r, g, b, None)
    r, g, b = px[:3]
    return (r, g, b, px[3] if len(px) > 3 else 0)


def _wire_value(r, g, b, w, order, bpp):
    seq = (g, r, b) if order == "grb" else (r, g, b)
    if bpp == 32:
        seq += (w,)
    v = 0
    for byte in seq:
        v = (v << 8) | byte
    return v


def _stitch(chains, gap_s=20e-6):
    """多链拼接（链间低电平 ≥ reset_s → 恰一次复位）。"""
    segs: list[tuple[float, int]] = []
    t0 = 0.0
    for wv in chains:
        off = t0 - wv.t_start
        segs.extend((float(t) + off, int(l))
                    for t, l in zip(wv.edges_t, wv.edges_levels))
        t0 = off + float(wv.t_end) + gap_s
    return DigitalWave.from_segments(["DIN"], 0, segs, t_end=t0)


def _cut(wave, te):
    """采集尾截断（te 后的沿全部丢弃）。"""
    m = wave.edges_t < te
    return DigitalWave(channels=wave.channels, initial=wave.initial,
                       t_start=wave.t_start, edges_t=wave.edges_t[m],
                       edges_levels=wave.edges_levels[m], t_end=te)


class TestWs2812RoundTrip:
    def test_ws1_timing_order_bits_matrix(self):
        """时序两档 × grb/rgb × 24/32 位全交叉：像素与 value 零误差。"""
        base = BOUNDARY + [(1, 2, 3)]
        for fam, kw in FAMILIES.items():
            for order in ("grb", "rgb"):
                for bpp in (24, 32):
                    pix = base if bpp == 24 else [p + (0x0F,) for p in base]
                    wave = encode_ws2812(pix, order=order, bits_per_pixel=bpp, **kw)
                    evs = run_ws2812(wave, order=order, bits_per_pixel=bpp, **kw)
                    ps = [e for e in evs if e.kind == "ws2812.pixel"]
                    assert _rgb(ps) == [_norm(p, bpp) for p in pix], \
                        f"{fam}/{order}/{bpp}bpp"
                    assert [e.value for e in ps] == \
                        [_wire_value(*_norm(p, bpp), order, bpp) for p in pix]
                    assert len([e for e in evs if e.kind == "ws2812.reset"]) == 1
                    assert all(not e.errors for e in evs), f"{fam}/{order}/{bpp}bpp"

    def test_ws2_boundary_colors_counts_1_to_8(self):
        """像素数 1–8 × 边界色 0x000000/0xFFFFFF/0x55AA55：index 连续零误差。"""
        for n in range(1, 9):
            pix = [BOUNDARY[i % 3] for i in range(n)]
            evs = run_ws2812(encode_ws2812(pix))
            ps = [e for e in evs if e.kind == "ws2812.pixel"]
            assert _rgb(ps) == [_norm(p, 24) for p in pix], f"n={n}"
            assert [e.index for e in ps] == list(range(n))
            assert all(not e.errors for e in evs)

    def test_ws3_random_matrix(self):
        """随机数据（固定种子）：时序/字节序/位宽/像素数全随机 × 24 组。"""
        rng = random.Random(SEED)
        for i in range(24):
            fam = rng.choice(list(FAMILIES))
            order = rng.choice(("grb", "rgb"))
            bpp = rng.choice((24, 32))
            n = rng.randrange(1, 9)
            pix = []
            for _ in range(n):
                p = (rng.choice(BOUNDARY) if rng.random() < 0.4
                     else (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
                if bpp == 32 and rng.random() < 0.5:
                    p += (rng.choice((0, 255, rng.randrange(256))),)
                pix.append(p)
            wave = encode_ws2812(pix, order=order, bits_per_pixel=bpp,
                                 **FAMILIES[fam])
            evs = run_ws2812(wave, order=order, bits_per_pixel=bpp,
                             **FAMILIES[fam])
            assert _rgb([e for e in evs if e.kind == "ws2812.pixel"]) == \
                [_norm(p, bpp) for p in pix], f"#{i} {fam}/{order}/{bpp}bpp {pix}"
            assert all(not e.errors for e in evs)

    def test_ws4_multi_chain_reset_restarts_index(self):
        """复位分隔多链：reset 事件逐链一次、链内 index 归零、像素不断流。"""
        a = [(10, 20, 30), (40, 50, 60)]
        b = [(1, 2, 3), (4, 5, 6), (7, 8, 9)]
        evs = run_ws2812(_stitch([encode_ws2812(a), encode_ws2812(b)]))
        ps = [e for e in evs if e.kind == "ws2812.pixel"]
        resets = [e for e in evs if e.kind == "ws2812.reset"]
        assert _rgb(ps) == [_norm(p, 24) for p in a + b]
        assert [e.index for e in ps] == [0, 1, 0, 1, 2]  # 复位后重新开始下一链
        assert len(resets) == 2  # 链间 + 链尾
        assert resets[0].t_end <= ps[2].t_start  # 第二链从复位后开始
        assert all(not e.errors for e in evs)

    def test_ws5_no_reset_tail_and_truncation(self):
        """无锁存链尾照常解出；采集尾截断 → truncated，前序像素完整。"""
        pix = [(0x11, 0x22, 0x33), (0x44, 0x55, 0x66), (0x77, 0x88, 0x99)]
        evs = run_ws2812(encode_ws2812(pix, reset=False))
        assert not [e for e in evs if e.kind == "ws2812.reset"]
        assert _rgb([e for e in evs if e.kind == "ws2812.pixel"]) == \
            [_norm(p, 24) for p in pix]

        lead, bit_t = 1.25e-6, 1.25e-6
        cut = _cut(encode_ws2812(pix, reset=False), lead + 56 * bit_t)
        evs2 = run_ws2812(cut)
        ps2 = [e for e in evs2 if e.kind == "ws2812.pixel"]
        assert len(ps2) == 3
        assert _rgb(ps2[:2]) == [_norm(p, 24) for p in pix[:2]]
        assert "truncated" in ps2[2].errors and ps2[2].ann_class == "err"
        assert not [e for e in evs2 if e.kind == "ws2812.reset"]

    def test_ws6_ambiguous_bit_injection(self):
        """错误注入：jitter_s 把 0 位高宽推入死区 → ambiguous_bit、数值照常解出。"""
        pix = [(0x00, 0xFF, 0x00), (0x55, 0xAA, 0x55)]
        # 0 位高宽 350→450ns：|450−525|=75ns ≤ 死区 87.5ns；仍 < 阈值 → 数值不变
        evs = run_ws2812(encode_ws2812(pix, jitter_s=100e-9))
        ps = [e for e in evs if e.kind == "ws2812.pixel"]
        assert any("ambiguous_bit" in e.errors for e in ps)  # 注入生效
        assert all(set(e.errors) <= {"ambiguous_bit"} for e in evs)
        assert _rgb(ps) == [_norm(p, 24) for p in pix]  # 数值照常解出（ADR-004）
        assert len(ps) == 2  # 解码不中断

        # 更大抖动越过阈值：0 位被判 1（诚实误判）——错误字段在、解码不中断
        evs2 = run_ws2812(encode_ws2812(pix, jitter_s=200e-9))
        ps2 = [e for e in evs2 if e.kind == "ws2812.pixel"]
        assert len(ps2) == 2
        assert all("ambiguous_bit" in e.errors for e in ps2)  # 全部 0 位进死区
        assert _rgb(ps2) != [_norm(p, 24) for p in pix]  # 判决按阈值，数值如实翻转

    def test_ws7_analog_slicer_path(self):
        """必做切片路径：analogify（摆率/噪声）→ SlicerNode → 解码与数字路径一致。"""
        from decodehub.decode.synth import analogify

        rng = random.Random(SEED + 7)
        pix = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(5)]
        digital = encode_ws2812(pix)

        def _sliced(fs, rise_s=0.0, noise=0.0, seed=0):
            ch = analogify(digital, "DIN", fs=fs, v_low=0.0, v_high=3.3,
                           rise_s=rise_s, noise_sigma=noise, seed=seed)
            return SlicerNode().run(
                {"in": [ch]},
                {"threshold": None, "hysteresis": None, "names": []},
            )["out"]

        expected = [_norm(p, 24) for p in pix]
        # 干净切片（50 MHz，T0H≈17.5 样点，量化 ±20ns ≪ 死区边距）→ 零误报
        evs = run_ws2812(_sliced(50_000_000, noise=0.02, seed=11))
        assert _rgb([e for e in evs if e.kind == "ws2812.pixel"]) == expected
        assert all(not e.errors for e in evs)
        # 劣化切片（10 MHz：量化把高宽推近死区）→ 数值一致，至多 ambiguous_bit
        evs2 = run_ws2812(_sliced(10_000_000, noise=0.03, seed=12))
        assert _rgb([e for e in evs2 if e.kind == "ws2812.pixel"]) == expected
        assert all(set(e.errors) <= {"ambiguous_bit"} for e in evs2)
        # 摆率真实化（120ns 沿 + 噪声）→ 像素仍一致
        evs3 = run_ws2812(_sliced(25_000_000, rise_s=1.2e-7, noise=0.03, seed=13))
        assert _rgb([e for e in evs3 if e.kind == "ws2812.pixel"]) == expected
        assert all(set(e.errors) <= {"ambiguous_bit"} for e in evs3)

    def test_ws10_time_ordered_and_schema_valid(self):
        """事件全局时间有序；to_dict() 通过发布 schema 校验（kind/字段/错误码）。"""
        rng = random.Random(SEED + 10)
        pix = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(4)]
        evs = run_ws2812(_stitch([encode_ws2812(pix), encode_ws2812(pix[::-1])]))
        ts = [(e.t_start, e.t_end) for e in evs]
        assert ts == sorted(ts)
        kinds = {e.kind for e in evs}
        assert kinds == {"ws2812.pixel", "ws2812.reset"}
        for e in evs:
            d = e.to_dict()  # validate_event：kind 注册 + 字段契约 + 错误码词表
            assert d["kind"] == e.kind and d["schema_version"] == "1.0"
