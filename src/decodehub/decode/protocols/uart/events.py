"""UART 事件类型（原集中于 decode/events.py，ADR-026 迁入协议目录）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class UartEvent(DecodedEvent):
    value: int = 0
    parity: str = "N"
    data_bits: int = 8
