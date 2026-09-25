"""A429 往返属性测试（矩阵 A429 行，docs/60-testing.md）。

核心不变量：decode(encode(words, cfg+扰动), cfg) == words。
ARINC 429：差分双极性 RZ 三态、32 位定长字、gap 定界（无同步字）。
"""

import random

import pytest

from decodehub.decode.protocols.a429.decode import A429DecodeNode
from decodehub.decode.protocols.a429.encode import encode_a429, word_bits
from decodehub.shared.waves import DigitalWave

SEED = 20260926
T_BIT = 1e-5  # 100 kbps


def _params(**overrides):
    params = {name: decl.default for name, decl in A429DecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_a429(wave, **overrides):
    return A429DecodeNode().run({"in": wave}, _params(**overrides))["out"]


def words_of(events):
    return [e for e in events if e.kind == "a429.word"]


def warns_of(events):
    return [e for e in events if e.kind == "a429.warn"]


def tuples_of(events):
    return [(e.label_id, e.sdi, e.data, e.ssm) for e in words_of(events)]


def _rand_words(rng: random.Random, n: int) -> list[tuple]:
    """随机字矩阵：随机 label/data × SDI/SSM 边界值（0/3）与 8 进制串 label。"""
    out = []
    for i in range(n):
        label = rng.choice([0o0, 0o377, rng.randrange(256), rng.randrange(256)])
        sdi = rng.choice([0, 3, rng.randrange(4)])
        data = rng.choice([0, (1 << 19) - 1, rng.getrandbits(19), rng.getrandbits(19)])
        ssm = rng.choice([0, 3, rng.randrange(4)])
        out.append((label, sdi, data, ssm))
    return out


def _expect_clean(events, words):
    assert tuples_of(events) == [tuple(w) for w in words]
    assert all(not e.errors and e.parity_ok for e in words_of(events))
    assert not warns_of(events)
    ts = [e.t_start for e in events]
    assert ts == sorted(ts)  # Saleae 不变量：事件全局时间有序


# ---- A429-1 速率矩阵 × auto/显式 × 随机字往返 ------------------------------

def test_a429_1_speed_matrix_roundtrip():
    rng = random.Random(SEED)
    for speed in ("100k", "12.5k"):
        words = _rand_words(rng, 12)
        for dec_speed in (speed, "auto"):
            wave = encode_a429(words, speed=speed, min_gap_bits=4)
            _expect_clean(run_a429(wave, speed=dec_speed), words)


def test_a429_1_octal_string_label_and_hz_speed():
    words = [("205", 0, 0x15555, 0), ("377o", 3, 1, 3)]  # 8 进制串（可带 o 后缀）
    by_int = [(0o205, 0, 0x15555, 0), (0o377, 3, 1, 3)]
    wave = encode_a429(words, speed=12500.0)  # speed 也接受 Hz 数值
    _expect_clean(run_a429(wave), by_int)
    # word_bits 两种入参等价
    assert word_bits("205", 0, 0, 0) == word_bits(0o205, 0, 0, 0)


# ---- A429-2 gap 定界边界（恰 min_gap_bits vs 不足） ------------------------

def test_a429_2_gap_boundary_exactly_min():
    """字间隔恰 = min_gap_bits（4）位：干净定界，零告警。"""
    words = _rand_words(random.Random(SEED + 1), 5)
    wave = encode_a429(words, speed="100k", min_gap_bits=4)
    _expect_clean(run_a429(wave, min_gap_bits=4), words)


def test_a429_2_gap_one_bit_short_does_not_split_but_still_decodes():
    """字间隔 3 位（< min_gap_bits）：不构成边界 → 间隔不足告警；
    脉冲自时钟保证两字数值仍逐位解出（半位容差外不断流）。"""
    words = _rand_words(random.Random(SEED + 2), 4)
    wave = encode_a429(words, speed="100k", min_gap_bits=3)   # 线上 gap = 3 位
    events = run_a429(wave, min_gap_bits=4)
    assert tuples_of(events) == [tuple(w) for w in words]
    under = [e for e in warns_of(events) if "gap_violation" in e.errors]
    assert len(under) == len(words) - 1                        # 每个不足间隔各一次
    assert all("truncated" not in e.errors for e in words_of(events))


def test_a429_2_min_gap_bits_param_semantics():
    """同一条 4 位 gap 波形：阈值 6 位 → 判欠间隔告警；阈值 2 位 → 干净。"""
    words = _rand_words(random.Random(SEED + 3), 3)
    wave = encode_a429(words, min_gap_bits=4)
    assert not warns_of(run_a429(wave, min_gap_bits=2))
    fused = run_a429(wave, min_gap_bits=6)
    assert tuples_of(fused) == [tuple(w) for w in words]       # 数值仍全对
    assert warns_of(fused)


# ---- A429-3 奇校验错误注入（不中断码流） -----------------------------------

def test_a429_3_parity_error_detected_and_stream_continues():
    words = _rand_words(random.Random(SEED + 4), 6)
    bad = {1, 4}
    wave = encode_a429(words, parity_error_at=bad)
    events = run_a429(wave)
    got = words_of(events)
    assert tuples_of(events) == [tuple(w) for w in words]      # 数值照常解出
    for i, ev in enumerate(got):
        if i in bad:
            assert "parity" in ev.errors and not ev.parity_ok
        else:
            assert not ev.errors and ev.parity_ok
    assert not warns_of(events)                                # 错误只落在字上


def test_a429_3_parity_single_int_injection():
    wave = encode_a429([(0o205, 0, 0, 0)], parity_error_at=0)
    (ev,) = words_of(run_a429(wave))
    assert "parity" in ev.errors and ev.label_id == 0o205


# ---- A429-4/5 扰动容差（抖动/钟漂/间隔抖动） -------------------------------

@pytest.mark.parametrize("jitter_ui,drift_ppm", [
    (0.05, 0.0), (0.15, 0.0), (0.2, 0.0),
    (0.0, 500.0), (0.0, 2000.0), (0.1, 1000.0),
])
def test_a429_4_jitter_drift_tolerance(jitter_ui, drift_ppm):
    words = _rand_words(random.Random(SEED + 5), 8)
    wave = encode_a429(words, jitter_ui=jitter_ui, drift_ppm=drift_ppm, seed=42)
    _expect_clean(run_a429(wave), words)


def test_a429_5_gap_jitter_within_tolerance_is_clean():
    """间隔 ±0.4 位抖动：最短 3.6 位 ≥ 3.5 位边界（半位容差）→ 零告警。"""
    words = _rand_words(random.Random(SEED + 6), 10)
    wave = encode_a429(words, gap_jitter_bits=0.4, seed=7)
    _expect_clean(run_a429(wave), words)


def test_a429_5_gap_jitter_below_min_warns_but_decodes():
    """间隔 ±1.5 位抖动：出现 < min_gap_bits 的超规范间隔 → 告警、数值全对。"""
    words = _rand_words(random.Random(SEED + 7), 12)
    wave = encode_a429(words, gap_jitter_bits=1.5, seed=11)
    events = run_a429(wave)
    assert tuples_of(events) == [tuple(w) for w in words]
    under = [e for e in warns_of(events) if "gap_violation" in e.errors]
    assert under  # 确实制造出了欠间隔


# ---- A429-6 连续字流 + 事件有序 ---------------------------------------------

def test_a429_6_continuous_stream():
    rng = random.Random(SEED + 8)
    words = _rand_words(rng, 24)
    wave = encode_a429(words, min_gap_bits=4)
    _expect_clean(run_a429(wave), words)


# ---- A429-7 采集尾截断 ------------------------------------------------------

def test_a429_7_truncated_at_capture_end():
    words = _rand_words(random.Random(SEED + 9), 3)
    wave = encode_a429(words)
    te = 8e-5 + 42 * T_BIT  # 第 2 字第 11 位附近截断
    m = wave.edges_t < te
    cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                      t_start=wave.t_start, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=te)
    events = run_a429(cut)
    got = words_of(events)
    assert len(got) == 2
    assert not got[0].errors and got[0].data == words[0][2]
    assert "truncated" in got[1].errors and got[1].parity_ok is False


# ---- A429-8 混两档速率（auto 告警、按较快档解码） ---------------------------

def _merge(waves, idle: float) -> DigitalWave:
    segs: list[tuple[float, int]] = []
    off = 0.0
    for w in waves:
        segs += [(float(t) + off, int(l)) for t, l in zip(w.edges_t, w.edges_levels)]
        off = w.t_end + idle
    return DigitalWave.from_segments(("APOS", "ANEG"), 0, segs, t_end=off)


def test_a429_8_mixed_speed_warns_and_decodes_fast_lane():
    words = _rand_words(random.Random(SEED + 10), 6)
    fast, slow = encode_a429(words[:3], speed="100k"), encode_a429(words[3:], speed="12.5k")
    events = run_a429(_merge([fast, slow], idle=1e-4))         # speed=auto
    mixed = [e for e in warns_of(events) if "speed-mixed" in e.errors]
    assert len(mixed) == 1
    clean = [e for e in words_of(events) if not e.errors]
    assert [(e.label_id, e.sdi, e.data, e.ssm) for e in clean] == \
        [tuple(w) for w in words[:3]]                          # 较快档照常解出
    assert any("truncated" in e.errors for e in words_of(events))  # 慢速档诚实降级


# ---- A429-9 线对双高（非法电平态） ------------------------------------------

def test_a429_9_invalid_level_both_high():
    words = [(0o205, 1, 12345, 2), (0o17, 0, 999, 3)]
    wave = encode_a429(words)
    t_inj = 4.1e-4                                             # 恰在字间 NULL 内
    segs = []
    for t, l in zip(wave.edges_t, wave.edges_levels):
        if float(t) > t_inj and not any(s[0] == t_inj for s in segs):
            segs.append((t_inj, 0b11))
        segs.append((float(t), int(l)))
    bad = DigitalWave.from_segments(("APOS", "ANEG"), 0, segs, t_end=wave.t_end)
    events = run_a429(bad)
    inv = [e for e in warns_of(events) if "invalid-level" in e.errors]
    assert len(inv) == 1
    _expect_clean([e for e in events if e.kind == "a429.word"], words)


# ---- A429-10 独立锚点：手写线上位序（不经 word_bits/encode_a429） -----------

def _emit_hand_bits(bits: list[int], t0: float, t_bit: float = T_BIT):
    """手写线上位序 → 三态段流（前半脉冲 + 后半 NULL，1=HI / 0=LO）。"""
    segs: list[tuple[float, int]] = []
    t = t0
    for b in bits:
        segs.append((t, 0b01 if b else 0b10))
        t += t_bit / 2
        segs.append((t, 0b00))
        t += t_bit / 2
    return segs, t


def test_a429_10_handwritten_wire_bit_order_anchor():
    """字段抽取不依赖编码器自证：label 205o 线上 = MSB 先行 1,0,0,0,0,1,0,1；
    SDI/data/SSM 均 LSB 先行；奇校验（全 0 字 P=1）。"""
    word_a = [1, 0, 0, 0, 0, 1, 0, 1]        # label 205o（MSB 先行）
    word_a += [0, 1]                         # SDI=2（LSB 先行）
    word_a += [0, 0, 1] + [0] * 16           # data=4（LSB 先行，19 位）
    word_a += [1, 0]                         # SSM=1（LSB 先行）
    ones = sum(word_a)
    word_a.append((ones + 1) % 2)            # 奇校验 → 全字 1 的个数为奇
    word_b = [0] * 31 + [1]                  # 全 0 字 + P=1（奇校验锚点）
    segs, t = _emit_hand_bits(word_a, 8e-5)
    segs2, t2 = _emit_hand_bits(word_b, t + 4 * T_BIT)         # 4 位 gap
    wave = DigitalWave.from_segments(("APOS", "ANEG"), 0, segs + segs2, t_end=t2 + T_BIT)
    got = words_of(run_a429(wave))
    assert [(e.label_id, e.sdi, e.data, e.ssm) for e in got] == \
        [(0o205, 2, 4, 1), (0, 0, 0, 0)]
    assert all(e.parity_ok and not e.errors for e in got)
    # label 若按 LSB 先行误读会得 0o241 —— 断言反转语义真实生效
    assert got[0].label_id == 0o205 and got[0].label_id != 0o241


# ---- A429-11 fmt 只影响呈现注释 ---------------------------------------------

def test_a429_11_fmt_annotation_only():
    wave = encode_a429([(0o205, 0, 3, 1)])
    labels = {}
    for fmt in ("bnr", "bcd", "raw"):
        (ev,) = words_of(run_a429(wave, fmt=fmt))
        labels[fmt] = ev.label
        assert (ev.label_id, ev.sdi, ev.data, ev.ssm) == (0o205, 0, 3, 1)
        assert not ev.errors
    assert "(BNR +3)" in labels["bnr"]
    assert "(BCD " in labels["bcd"] and "(RAW 0x00003)" in labels["raw"]
    assert labels["bnr"] != labels["raw"]


# ---- A429-12 事件 schema / 通道配置错误 --------------------------------------

def test_a429_12_event_to_dict_passes_schema():
    wave = encode_a429([(0o205, 1, 7, 2)])
    (ev,) = words_of(run_a429(wave))
    d = ev.to_dict()                       # 未注册字段/kind/错误码都会在此抛错
    assert d["kind"] == "a429.word" and d["label_id"] == 0o205
    assert d["schema_version"] == "1.0"
    warn = A429DecodeNode().run(
        {"in": encode_a429([(0o1, 0, 0, 0), (0o2, 0, 0, 0)], min_gap_bits=3)},
        _params(min_gap_bits=4))["out"]
    warns = warns_of(warn)
    assert warns and warns[0].to_dict()["errors"] == ["gap_violation"]


def test_a429_12_channel_config_errors_fail_fast():
    wave = encode_a429([(0o1, 0, 0, 0)])
    with pytest.raises(ValueError, match="通道"):
        run_a429(wave, apos="NOPE")
    with pytest.raises(ValueError, match="不同通道"):
        run_a429(wave, aneg="APOS")


# ---- A429-13 随机矩阵：双档速率 × 参数全交叉 --------------------------------

def test_a429_13_random_matrix_full_cross():
    rng = random.Random(SEED + 11)
    for speed in ("100k", "12.5k"):
        for gap in (4, 5, 8):
            words = _rand_words(rng, 8)
            wave = encode_a429(words, speed=speed, min_gap_bits=gap,
                               jitter_ui=0.1, gap_jitter_bits=0.3, seed=rng.randrange(1 << 30))
            _expect_clean(run_a429(wave, speed=speed, min_gap_bits=gap), words)


# ---- A429-14 模拟路径（analogify + slicer，差分对逐线切片） ------------------

def test_a429_14_analog_path_via_slicer():
    from decodehub.decode.nodes.slicer import SlicerNode
    from decodehub.decode.synth import analogify

    words = _rand_words(random.Random(SEED + 12), 6)
    digital = encode_a429(words, speed="100k")
    fs = 5_000_000  # 5 MHz ≈ 50 样点/位
    analogs = [analogify(digital, name, fs=fs, v_low=0.0, v_high=3.3,
                         rise_s=4e-7, noise_sigma=0.02, seed=9)
               for name in digital.channels]
    sliced = SlicerNode().run(
        {"in": analogs},
        {"threshold": None, "hysteresis": None, "names": []},
    )["out"]
    _expect_clean(run_a429(sliced, speed="100k"), words)
