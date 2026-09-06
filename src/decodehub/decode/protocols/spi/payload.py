"""SPI 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    words = getattr(ev, "words", None)
    mosi = [w[0] for w in words if w[0] is not None]
    return bytes(mosi) if mosi else None


register_payload_extractor("spi", _payload)
