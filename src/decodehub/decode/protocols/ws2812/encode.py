"""WS2812 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

from ....shared.waves import DigitalWave

_RESET_TAIL_S = 60e-6  # 锁存低电平时长（规格下限 50µs + 20% 裕量，保证被判为复位）


def encode_ws2812(
    pixels,
    *,
    order: str = "grb",
    bits_per_pixel: int = 24,
    t0h_s: float = 0.35e-6,
    t1h_s: float = 0.7e-6,
    t_low: float = 1.25e-6,
    reset: bool = True,
    jitter_s: float = 0.0,
) -> DigitalWave:
    """(r,g,b[,w]) 像素元组列表 → 单通道 DIN NRZ 波形。

    每位 = 高脉冲（T0H/T1H）+ 低填充至位周期 t_low；仅记录变化沿，经
    ``DigitalWave.from_segments`` 压缩。``reset=True`` 在链尾追加 ≥ reset_s
    判决下限的锁存低电平。扰动参数：

    - ``jitter_s``：全部下降沿确定性延迟（无随机数）——把高脉冲宽度推入
      判决死区即可制造 ambiguous_bit 样本；越过下一位上升沿属契约错误。

    纯函数；契约错误（非法 order/位宽/颜色分量/时序矛盾）一律 ValueError。
    """
    if order not in ("grb", "rgb"):
        raise ValueError(f"order 须为 grb/rgb，得到 {order!r}")
    if bits_per_pixel not in (24, 32):
        raise ValueError(f"bits_per_pixel 须为 24/32，得到 {bits_per_pixel}")
    if t0h_s <= 0 or t1h_s <= 0:
        raise ValueError("T0H/T1H 必须为正")
    t_max_h = max(t0h_s, t1h_s)
    if t_low <= t_max_h:
        raise ValueError(f"位周期 t_low={t_low!r} 必须大于最高脉宽 {t_max_h!r}")
    if jitter_s < 0:
        raise ValueError(f"jitter_s 不能为负: {jitter_s!r}")
    if pixels and jitter_s >= t_low - t_max_h:
        raise ValueError("jitter_s 过大：延迟后的下降沿会越过下一位上升沿")

    segs: list[tuple[float, int]] = []
    t = t_low  # 前导低电平一个位周期（首沿为真实上升沿）
    for px in pixels:
        tup = tuple(int(v) for v in px)
        if bits_per_pixel == 24:
            if len(tup) != 3:
                raise ValueError(f"24 位像素须为 (r,g,b)，得到长度 {len(tup)}: {px!r}")
            r, g, b = tup
            wire = (g, r, b) if order == "grb" else (r, g, b)
        else:
            if len(tup) not in (3, 4):
                raise ValueError(f"32 位像素须为 (r,g,b[,w])，得到长度 {len(tup)}: {px!r}")
            r, g, b = tup[:3]
            w = tup[3] if len(tup) == 4 else 0
            wire = (g, r, b, w) if order == "grb" else (r, g, b, w)
        for byte in wire:
            if not 0 <= byte <= 255:
                raise ValueError(f"颜色分量超出 0–255: {px!r}")
            for k in range(7, -1, -1):  # MSB 先行
                th = t1h_s if (byte >> k) & 1 else t0h_s
                segs.append((t, 1))
                segs.append((t + th + jitter_s, 0))
                t += t_low
    if pixels and reset:
        t += _RESET_TAIL_S  # 链尾锁存低电平（≥ 50µs 判决下限）
    return DigitalWave.from_segments(["DIN"], 0, segs, t_end=t)
