"""UDP 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import UdpEvent
from ...presentation import Presentation, ascii_byte as _ascii, register_presentation

_HEX_PREFIX = 16      # CSV 数据列最多展示前 16 字节（不整格倾倒）


def _is_datagram(ev: UdpEvent) -> bool:
    return ev.kind == "udp.datagram"


def _detail(ev: UdpEvent) -> str:
    if _is_datagram(ev) and ev.payload:
        asc = "".join(_ascii(b) for b in ev.payload[:16])
        return f"{ev.label} '{asc}'"
    return ev.label


def _data_hex(ev: UdpEvent) -> str:
    if not _is_datagram(ev) or not ev.payload:
        return ""
    head = " ".join(f"{b:02X}" for b in ev.payload[:_HEX_PREFIX])
    if len(ev.payload) > _HEX_PREFIX:
        head += f" …+{len(ev.payload) - _HEX_PREFIX}B"
    return head


register_presentation(Presentation(
    protocol="udp",
    kind_cn={"udp.datagram": "UDP 数据报"},
    detail_fn=_detail,
    event_fields=("sport", "dport", "length", "checksum", "checksum_ok",
                  "payload", "padded"),
    csv_columns=(
        ("udp_sport", lambda ev: ev.sport if _is_datagram(ev) else ""),
        ("udp_dport", lambda ev: ev.dport if _is_datagram(ev) else ""),
        ("udp_len", lambda ev: ev.length if _is_datagram(ev) else ""),
        ("udp_csum", lambda ev: (hex(ev.checksum) if ev.checksum else "none")
         if _is_datagram(ev) else ""),
        ("udp_data_hex", _data_hex),
    ),
    preview_kinds=("udp.datagram",),
))
