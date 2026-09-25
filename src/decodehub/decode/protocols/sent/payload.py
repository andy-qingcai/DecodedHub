"""SENT 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    """sent.frame 的 24 bit 数据 → 3 字节（MSB nibble first → MSB byte first）。"""
    data = getattr(ev, "data", None)
    if ev.kind != "sent.frame" or not data:
        return None
    return bytes([(data >> 16) & 0xFF, (data >> 8) & 0xFF, data & 0xFF])


register_payload_extractor("sent", _payload)
