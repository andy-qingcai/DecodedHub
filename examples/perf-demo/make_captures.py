#!/usr/bin/env python
"""合成 examples/perf-demo 的两份 SPI 采集（固件性能回归演示，ADR-028）。

同一组 SPI 事务造两版波形（freq=2MHz → 位时钟 0.5µs，模式 0）：

  captures/spi_slow.csv  cs_lead_clocks=19 → CS 激活到首采样沿 ≈ 10µs（优化前：
                           固件在 CS 拉低后空转 ~9.5µs 才启动传输）
  captures/spi_fast.csv  cs_lead_clocks=0  → ≈ 0.5µs（优化后）

跑起来：

    python make_captures.py [输出目录=本目录]
    decodehub validate
    decodehub run --run slow
    decodehub run --run fast
    decodehub diff --perf reports/slow/spi_slow/perf.json reports/fast/spi_fast/perf.json

期望：diff 报 cs_to_first_clk 的 Δ≈−9.5µs 且判定 REGRESSION（退出码 1）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "src"))

from decodehub.decode.synth import encode_spi, save_kingst_csv  # noqa: E402

WORDS = [0xA5, 0x5A, 0x3C, 0xC3, 0x0F, 0xF0]
CS_WORDS = [2, 1, 3]  # 3 次 CS 断言：2 词 + 1 词 + 3 词
FREQ = 2e6            # 位时钟 0.5µs


def make(out: Path) -> None:
    cap = out / "captures"
    cap.mkdir(parents=True, exist_ok=True)
    for name, lead in (("spi_slow", 19), ("spi_fast", 0)):
        wave = encode_spi(WORDS, freq=FREQ, cs_words=CS_WORDS, cs_lead_clocks=lead)
        save_kingst_csv(wave, cap / f"{name}.csv")
        print(f"已生成 captures/{name}.csv（cs_lead_clocks={lead}）")


if __name__ == "__main__":
    make(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
