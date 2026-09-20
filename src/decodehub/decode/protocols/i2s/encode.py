"""I2S 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

from ....shared.waves import DigitalWave


def encode_i2s(
    words,
    *,
    sck_hz: float = 1e6,
    word_bits: int = 16,
    slot_bits: int | None = None,
    format: str = "i2s",
    ws_low_left: bool = True,
) -> DigitalWave:
    """采样值序列 → I2S 三通道波形（SCK/WS/SD；偶数位=左声道、奇数位=右声道）。

    每槽 = slot_bits 个 SCK 周期；WS 与 SD 均于 SCK 下降沿切换（WS 沿领先
    槽首上升沿半周期）、SD 于上升沿被采样。标准 i2s 格式槽首拍为延迟位
    （驱动 0，无信息），词位 MSB 先行自第 2 拍起；lj 自首拍、rj 对齐槽末。
    填充拍驱动 0。契约：i2s 要求 slot_bits ≥ word_bits+1（WS 领先 MSB 一拍）；
    lj/rj 要求 slot_bits ≥ word_bits；采样值须落在词宽内。
    """
    if format not in ("i2s", "lj", "rj"):
        raise ValueError(f"未知对齐格式: {format!r}（可选 i2s/lj/rj）")
    if slot_bits is None:
        slot_bits = word_bits + (1 if format == "i2s" else 0)
    if format == "i2s":
        if slot_bits < word_bits + 1:
            raise ValueError(
                f"标准 I2S 槽宽须 ≥ 词宽+1（WS 领先 MSB 一拍）：slot_bits={slot_bits} < {word_bits}+1")
    elif slot_bits < word_bits:
        raise ValueError(f"槽宽须 ≥ 词宽：slot_bits={slot_bits} < word_bits={word_bits}")

    half = 0.5 / float(sck_hz)
    first_ws = 0 if ws_low_left else 1               # 首槽 = 左声道
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"SCK": 0, "WS": 1 - first_ws, "SD": 0}    # 起始取反 → 首槽 WS 沿必现
    t = 4 * half

    def set_(dt: float, **kw) -> None:
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))

    for i, v in enumerate(words):
        if not 0 <= v < (1 << word_bits):
            raise ValueError(f"采样值 {v:#x} 超出 {word_bits} 位词宽")
        left = i % 2 == 0
        ws_lvl = (0 if left else 1) if ws_low_left else (1 if left else 0)
        for k in range(slot_bits):
            if format == "i2s":
                sd = (v >> (word_bits - k)) & 1 if 1 <= k <= word_bits else 0
            elif format == "lj":
                sd = (v >> (word_bits - 1 - k)) & 1 if k < word_bits else 0
            else:                                # rj：LSB 对槽末
                sd = (v >> (slot_bits - 1 - k)) & 1 if k >= slot_bits - word_bits else 0
            if k == 0:
                set_(half, SCK=0, SD=sd, WS=ws_lvl)   # 下降沿：SD 切换 + WS 翻转
            else:
                set_(half, SCK=0, SD=sd)         # 下降沿：SD 切换
            set_(half, SCK=1)                    # 上升沿：采样
    t += 2 * half

    segs: list[tuple[float, int]] = []
    state = -1
    for tt, st in snaps:
        mask = (st["SCK"] << 0) | (st["WS"] << 1) | (st["SD"] << 2)
        if mask != state:
            state = mask
            segs.append((tt, mask))
    return DigitalWave.from_segments(("SCK", "WS", "SD"), 0, segs, t_end=t)
