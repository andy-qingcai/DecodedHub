"""LIN 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    if ev.kind != "lin.frame":
        return None
    data = getattr(ev, "data", None)
    return bytes(data) if data else None


register_payload_extractor("lin", _payload)
