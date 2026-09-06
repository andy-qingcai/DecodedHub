"""Downlink 事件类型（原集中于 decode/events.py，ADR-026 迁入协议目录）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class DownlinkEvent(DecodedEvent):
    """下行 DBPSK 包（kind ∈ downlink.packet / downlink.warn）。

    槽位锚定在上行帧网格（delta 自校准，ADR-011）；value = 16 差分数据位
    （1 = 相对前符号相位翻转）组装值；value_inv 为反相解读（排查用）。
    """

    value: int = 0
    value_inv: int = 0
    bits: list[int] = field(default_factory=list)
    slot: int = 0
    frame: int = 0
    fc_est: float = 0.0
    confidence: float = 0.0
