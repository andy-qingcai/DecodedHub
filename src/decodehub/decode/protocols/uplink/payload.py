"""Uplink 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import bits_to_bytes, register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    bits = getattr(ev, "data_bits", None)
    return bits_to_bytes(bits) if bits else None


register_payload_extractor("uplink", _payload)
