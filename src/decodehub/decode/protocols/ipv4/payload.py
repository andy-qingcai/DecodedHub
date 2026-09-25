"""IPv4 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。

ipv4.packet 的 payload 字节是下游分层链（ipv4 → tcp / udp，ADR-027）与
字段规格引擎（docs/43）的挂载点。
"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    data = getattr(ev, "payload", None)
    return bytes(data) if data else None


register_payload_extractor("ipv4", _payload)
