"""Uplink 事件类型（原集中于 decode/events.py，ADR-026 迁入协议目录）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class UplinkEvent(DecodedEvent):
    """上行 DSSS 帧（kind ∈ uplink.frame / uplink.warn）。

    t_start = 帧首符号（前导第一符号）的解扩相关峰时刻；value = 数据 bit 组装值。
    """

    value: int = 0
    data_bits: list[int] = field(default_factory=list)
    pream_ok: bool = True
    confidence: float = 0.0
    burst: int = 0
