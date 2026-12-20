"""SPI 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave


def encode_spi(
    words,
    freq: float = 1e6,
    cpol: int = 0,
    cpha: int = 0,
    word_bits: int = 8,
    bit_order: str = "msb",
    cs_words: list[int] | None = None,
    with_miso: bool = False,
    cs_lead_clocks: int = 0,
) -> DigitalWave:
    """SPI 波形合成（通道 CLK, MOSI[, MISO], CS）。

    words: int 序列（MOSI）或 (mosi, miso) 元组序列。
    cs_words: 每次 CS 断言包含的词数（缺省 1 词/CS）。
    cs_lead_clocks: CS 激活后先让 CLK 保持空闲电平空转 N 个位时钟再开始首词
    （模拟软件在 CS 拉低与启动传输之间的耗时；默认 0 = 原行为，不改变既有
    波形与测试）。lead 期间无任何边沿，解码器不受影响——性能度量层
    （decode/perf，ADR-028）用 ``first_after`` 指标量出这段延迟。
    """
    if not isinstance(cs_lead_clocks, int) or isinstance(cs_lead_clocks, bool):
        raise ValueError(f"cs_lead_clocks 必须是整数，实际为 {cs_lead_clocks!r}")
    if cs_lead_clocks < 0:
        raise ValueError(f"cs_lead_clocks 必须 ≥ 0，实际为 {cs_lead_clocks}")
    CLK_BIT, MOSI_BIT, MISO_BIT, CS_BIT = 0, 1, 2, 3
    bit_t = 1.0 / freq
    half = bit_t / 2
    t = 4 * bit_t
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"CLK": cpol, "MOSI": 0, "MISO": 0, "CS": 1}

    def set_(dt: float, **kw) -> float:
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))
        return t

    norm = []
    for w in words:
        if isinstance(w, tuple):
            norm.append(w)
        else:
            norm.append((w, w ^ 0x5A))

    groups: list[list[tuple[int, int]]] = []
    if cs_words:
        i = 0
        for n in cs_words:
            groups.append(norm[i : i + n])
            i += n
    else:
        groups = [[w] for w in norm]

    for g in groups:
        set_(half, CS=0)
        if cs_lead_clocks:
            # CS 已激活、CLK 保持空闲电平空转 N 个位时钟（无边沿 → 解码透明，
            # 只有 CS 激活 → 首采样沿的距离被拉长）
            set_(cs_lead_clocks * bit_t)
        for (mv, sv) in g:
            for k in range(word_bits):
                pos = (word_bits - 1 - k) if bit_order == "msb" else k
                mb = (mv >> pos) & 1
                sb = (sv >> pos) & 1
                if cpha == 0:
                    set_(half, MOSI=mb, **({"MISO": sb} if with_miso else {}))
                    set_(half, CLK=1 - cpol)   # 前导沿（采样）
                    set_(half, CLK=cpol)       # 后导沿
                else:
                    set_(0, CLK=1 - cpol, MOSI=mb, **({"MISO": sb} if with_miso else {}))
                    set_(half, CLK=cpol)       # 后导沿（采样）
                    set_(half)                 # 回到空闲前的小间隙
        set_(half, CS=1)
        t += 2 * bit_t

    names_all = ["CLK", "MOSI", "MISO", "CS"]
    segs = []
    for tt, st in snaps:
        mask = ((st["CLK"] << CLK_BIT) | (st["MOSI"] << MOSI_BIT)
                | (st["MISO"] << MISO_BIT) | (st["CS"] << CS_BIT))
        segs.append((tt, mask))
    initial = (cpol << CLK_BIT) | (1 << CS_BIT)
    full = DigitalWave.from_segments(tuple(names_all), initial, segs, t_end=t)
    keep = ["CLK", "MOSI", "CS"] if not with_miso else names_all
    return full.select(keep)
