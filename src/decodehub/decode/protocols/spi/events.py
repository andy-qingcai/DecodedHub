"""SPI 事件类型（原集中于 decode/events.py，ADR-026 迁入协议目录）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class SpiEvent(DecodedEvent):
    mosi: int | None = None
    miso: int | None = None
    word_bits: int = 8
    words: list[tuple[int | None, int | None]] = field(default_factory=list)  # transfer 级；缺侧 = None（与 word 事件一致）
