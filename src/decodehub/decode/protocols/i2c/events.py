"""I2C 事件类型（原集中于 decode/events.py，ADR-026 迁入协议目录）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class I2cEvent(DecodedEvent):
    address: int | None = None
    is_10bit: bool = False
    read: bool | None = None
    data_bytes: list[int] = field(default_factory=list)
    acks: list[bool] = field(default_factory=list)  # True = ACK
    byte_index: int = 0
