"""IPv4 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import Ipv4Event
from ...presentation import Presentation, register_presentation

_HEX_PREFIX = 16      # CSV 数据列最多展示前 16 字节（不整格倾倒）


def _is_packet(ev: Ipv4Event) -> bool:
    return ev.kind == "ipv4.packet"


def _frag(ev: Ipv4Event) -> str:
    flags = []
    if ev.df:
        flags.append("DF")
    if ev.mf:
        flags.append("MF" + (f"+{ev.frag_offset}" if ev.frag_offset else ""))
    elif ev.frag_offset:
        flags.append(f"FO+{ev.frag_offset}")
    return ",".join(flags)


def _data_hex(ev: Ipv4Event) -> str:
    if not _is_packet(ev) or not ev.payload:
        return ""
    head = " ".join(f"{b:02X}" for b in ev.payload[:_HEX_PREFIX])
    if len(ev.payload) > _HEX_PREFIX:
        head += f" …+{len(ev.payload) - _HEX_PREFIX}B"
    return head


register_presentation(Presentation(
    protocol="ipv4",
    kind_cn={"ipv4.packet": "IPv4 包"},
    event_fields=("version", "ihl", "dscp", "ecn", "total_len", "ident", "df",
                  "mf", "frag_offset", "ttl", "protocol", "checksum",
                  "checksum_ok", "src", "dst", "options_len", "payload", "padded"),
    csv_columns=(
        ("ip_version", lambda ev: ev.version if _is_packet(ev) else ""),
        ("ip_src", lambda ev: ev.src if _is_packet(ev) else ""),
        ("ip_dst", lambda ev: ev.dst if _is_packet(ev) else ""),
        ("ip_proto", lambda ev: ev.protocol if _is_packet(ev) else ""),
        ("ip_ttl", lambda ev: ev.ttl if _is_packet(ev) else ""),
        ("ip_id", lambda ev: f"0x{ev.ident:04X}" if _is_packet(ev) else ""),
        ("ip_len", lambda ev: ev.total_len if _is_packet(ev) else ""),
        ("ip_frag", _frag),
        ("ip_data_hex", _data_hex),
    ),
    preview_kinds=("ipv4.packet",),
))
