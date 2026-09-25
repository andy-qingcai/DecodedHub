"""A429 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave

# 两线位域快照（DigitalWave 低位在前）：bit0 = APOS，bit1 = ANEG
_HI = 0b01     # APOS 高 / ANEG 低 = 位值 1
_LO = 0b10     # APOS 低 / ANEG 高 = 位值 0
_NULL = 0b00


def _label_int(label) -> int:
    """label 接受 int 0–255 或八进制字符串（"205" / "205o" / "0o205"）。"""
    if isinstance(label, str):
        s = label.strip().lower().removesuffix("o")
        v = int(s, 8)
    else:
        v = int(label)
    if not 0 <= v <= 0xFF:
        raise ValueError(f"label {label!r} 超出 8 位（八进制 0–377）")
    return v


def word_bits(label, sdi: int, data: int, ssm: int) -> list[int]:
    """语义四元组 → 32 位线上位序（下标 0 = 字位 1，先传）。

    label MSB 先行（字位 1 = label 最高位）；SDI/data/SSM 均 LSB 先行；
    校验位收尾：全字 1 的个数为奇（奇校验）。
    """
    lv = _label_int(label)
    if not 0 <= int(sdi) <= 3:
        raise ValueError(f"SDI {sdi!r} 超出 2 位")
    if not 0 <= int(data) < (1 << 19):
        raise ValueError(f"data {data!r} 超出 19 位")
    if not 0 <= int(ssm) <= 3:
        raise ValueError(f"SSM {ssm!r} 超出 2 位")
    bits = [(lv >> k) & 1 for k in range(7, -1, -1)]          # label：MSB 先行
    bits += [int(sdi) & 1, (int(sdi) >> 1) & 1]               # SDI：LSB 先行
    bits += [(int(data) >> k) & 1 for k in range(19)]         # data：LSB 先行
    bits += [int(ssm) & 1, (int(ssm) >> 1) & 1]               # SSM：LSB 先行
    bits.append((sum(bits) + 1) % 2)                          # 奇校验
    return bits


def encode_a429(
    words,
    *,
    speed: str | float = "100k",
    min_gap_bits: int = 4,
    jitter_ui: float = 0.0,
    drift_ppm: float = 0.0,
    parity_error_at=None,
    gap_jitter_bits: float = 0.0,
    idle_bits: float = 8.0,
    seed: int | None = None,
) -> DigitalWave:
    """(label, sdi, data, ssm) 四元组列表 → A429 双线三态波形（APOS/ANEG）。

    每位 = 前半极性脉冲（1=HI / 0=LO）+ 后半 NULL；字间 = min_gap_bits 位
    NULL（RZ 三态保证每一位都自带脉冲沿，仅记录变化沿）。label 同
    ``word_bits`` 接受八进制串；``speed`` 接受 "100k"/"12.5k" 或 Hz 数值。

    扰动参数（错误注入/容差测试）：
    - ``jitter_ui``：每条边 ±0.25×UI 均匀抖动（maximum.accumulate 保单调）；
    - ``drift_ppm``：位周期按字序号递进缩放（发端钟差逐字累积）；
    - ``parity_error_at``：字下标（int 或 list），翻转其校验位；
    - ``gap_jitter_bits``：字间隔 ±均匀抖动（可制造 < min_gap_bits 的
      超规范短间隔，供 gap_violation 告警测试）；
    - ``idle_bits``：首字前导 NULL 位时间。
    """
    if isinstance(speed, str):
        if speed not in ("100k", "12.5k"):
            raise ValueError(f"speed {speed!r} 不在 100k/12.5k（或直接给 Hz 数值）")
        t_bit0 = 1.0 / {"100k": 100000.0, "12.5k": 12500.0}[speed]
    else:
        t_bit0 = 1.0 / float(speed)
    rng = np.random.default_rng(seed)
    bad_words = set()
    if parity_error_at is not None:
        bad_words = {parity_error_at} if isinstance(parity_error_at, int) \
            else set(parity_error_at)

    segs: list[tuple[float, int]] = []
    cur = _NULL
    t = idle_bits * t_bit0

    def emit(mask: int) -> None:
        nonlocal t, cur
        if mask != cur:
            segs.append((t, mask))
            cur = mask

    for wi, w in enumerate(words):
        label, sdi, data, ssm = w
        t_bit = t_bit0 * (1.0 + drift_ppm * 1e-6 * wi)   # 发端钟差按字递进
        if wi:
            gap = min_gap_bits
            if gap_jitter_bits:
                gap = max(0.0, gap + rng.uniform(-1.0, 1.0) * gap_jitter_bits)
            t += gap * t_bit                              # 字间 NULL（无沿）
        bits = word_bits(label, sdi, data, ssm)
        if wi in bad_words:
            bits[-1] ^= 1                                 # 翻转校验位 → parity 错
        for b in bits:
            emit(_HI if b else _LO)                       # 前半：极性脉冲
            t += t_bit / 2
            emit(_NULL)                                   # 后半：RZ 归零
            t += t_bit / 2
    t += t_bit0                                           # 尾部余量

    times = np.array([s[0] for s in segs], dtype=np.float64)
    levels = np.array([s[1] for s in segs], dtype=np.uint32)
    if jitter_ui > 0 and times.size:
        times = times + rng.uniform(-0.25, 0.25, times.size) * jitter_ui * t_bit0
        times = np.maximum.accumulate(times)              # 保持单调
        keep = np.concatenate(([True], np.diff(times) > 1e-15))
        times, levels = times[keep], levels[keep]
    return DigitalWave.from_segments(("APOS", "ANEG"), _NULL,
                                     list(zip(times, levels)), t_end=t)
