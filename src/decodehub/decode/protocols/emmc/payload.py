"""eMMC 载荷提取（fields 引擎钩子，ADR-016；随协议目录自动生效，ADR-026）。

emmc.data 的数据块字节与 emmc.resp（R2）的 128 位 CID/CSD 寄存器内容
皆经 ``data_bytes`` 提取。
"""

from __future__ import annotations

from ...events import DecodedEvent
from ...fields import register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    data = getattr(ev, "data_bytes", None)
    return bytes(data) if data else None


register_payload_extractor("emmc", _payload)
