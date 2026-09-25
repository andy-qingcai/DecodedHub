"""SENT 事件类型（SAE J2716；can/spi 先例：单类多 kind）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class SentEvent(DecodedEvent):
    """sent.frame / sent.nibble / sent.warn 共用载体。

    sent.frame  携带完整帧语义（status / data / crc / crc_ok / pause）。
    sent.nibble 细粒度 nibble（index / value / ticks），供时序图标注。
    sent.warn   作废帧（invalid_nibble）与采集尾截断（truncated）。
    """

    index: int = 0        # sent.nibble：帧内序号 0=status、1–6=data、7=CRC
    value: int = 0        # sent.nibble：解出的 4 bit 值 0–15
    ticks: float = 0.0    # sent.nibble：实测间隔（tick 数）
    status: int = 0       # sent.frame：status nibble 0–15
    data: int = 0         # sent.frame：24 bit 数据（MSB nibble first）
    crc: int = 0          # sent.frame：线上 CRC-4 nibble 原值 0–15
    crc_ok: bool = True   # sent.frame：CRC-4 校验结果
    pause: bool = False   # sent.frame：CRC 后是否观测到 pause pulse
