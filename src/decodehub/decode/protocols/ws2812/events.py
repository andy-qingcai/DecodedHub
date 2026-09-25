"""WS2812 事件类型（原集中于 decode/events.py 的协议迁编先例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class Ws2812Event(DecodedEvent):
    """ws2812.pixel / ws2812.reset 共用载体。

    index   像素在当前链内的序号（复位后归零；reset 事件恒 0）
    r/g/b   颜色分量 0–255（按 order 从线上字节解出）
    w       白色分量（仅 32 位 SK6812 族；24 位恒 None）
    bits    像素标称位宽 24/32（= bits_per_pixel 配置）
    value   线上 MSB-first 原始拼值（截断组为已收部分值，ADR-004 不丢信息）
    """

    index: int = 0
    r: int = 0
    g: int = 0
    b: int = 0
    w: int | None = None
    bits: int = 24
    value: int = 0
