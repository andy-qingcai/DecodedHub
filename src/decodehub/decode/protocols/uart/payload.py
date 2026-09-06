"""UART 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    if ev.kind != "uart.frame":
        return None
    width_bits = getattr(ev, "data_bits", 8)
    return (ev.value & ((1 << width_bits) - 1)).to_bytes(max(1, (width_bits + 7) // 8), "big")


register_payload_extractor("uart", _payload)
