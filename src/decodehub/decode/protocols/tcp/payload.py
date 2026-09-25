"""TCP 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。

tcp.segment 的 payload 字节（应用层数据）是字段规格引擎（docs/43）的挂载点。
"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    data = getattr(ev, "payload", None)
    return bytes(data) if data else None


register_payload_extractor("tcp", _payload)
