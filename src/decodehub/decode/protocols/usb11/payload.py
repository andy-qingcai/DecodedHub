"""USB 1.1 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    """usb11.data 的负载字节（其余 kind 无 data_bytes → None）。"""
    data = getattr(ev, "data_bytes", None)
    return bytes(data) if data else None


register_payload_extractor("usb11", _payload)
