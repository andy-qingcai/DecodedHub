"""I2S 事件类型（spi 先例：单类多 kind，ADR-026 迁入协议目录惯例）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class I2sEvent(DecodedEvent):
    """i2s.word / i2s.warn 共用载体（spi 先例：单类多 kind）。

    i2s.word 携带一个声道槽的采样值；i2s.warn 用于 SCK 停振等异常槽。
    """

    left: bool | None = None   # True=左声道（WS 低）/ False=右声道；warn 无归属
    value: int | None = None   # 采样值（MSB 先行解出）
    word_bits: int = 0         # 数据位宽（请求值；超槽时 form 标注、按可用位解出）
    slot_bits: int = 0         # 槽宽 = 槽内 SCK 上升沿数
