"""1-Wire 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _lsb_bits_to_bytes(bits: list[int]) -> bytes:
    """线序位流（LSB 先行）→ 字节（每 8 位一小端字节，尾部不足整字节丢弃）。"""
    out = bytearray()
    for i in range(0, len(bits) - 7, 8):
        v = 0
        for k, b in enumerate(bits[i:i + 8]):
            v |= (int(b) & 1) << k
        out.append(v)
    return bytes(out)


def _payload(ev: DecodedEvent) -> bytes | None:
    if ev.kind == "onewire.byte":
        return _lsb_bits_to_bytes(ev.bits) if ev.bits else None
    if ev.kind == "onewire.rom":
        rom_bits = ev.bits[0::3] if ev.direction == "search" else ev.bits
        return _lsb_bits_to_bytes(rom_bits) or None
    return None


register_payload_extractor("onewire", _payload)
