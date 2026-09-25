"""Ethernet 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。

ethernet.frame 的 payload 字节是上游分层链（ethernet → ipv4 → …，ADR-027）
的挂载点：字段规格引擎经本提取器取得帧负载再行切分。
"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    data = getattr(ev, "payload", None)
    return bytes(data) if data else None


register_payload_extractor("ethernet", _payload)
