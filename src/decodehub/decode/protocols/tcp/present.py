"""TCP 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .decode import flags_str
from .events import TcpEvent, TcpFlowEvent
from ...presentation import Presentation, ascii_byte as _ascii, register_presentation

_HEX_PREFIX = 16      # CSV 数据列最多展示前 16 字节（不整格倾倒）


def _is_segment(ev) -> bool:
    return isinstance(ev, TcpEvent) and ev.kind == "tcp.segment"


def _is_flow(ev) -> bool:
    return isinstance(ev, TcpFlowEvent) and ev.kind == "tcp.flow"


def _detail(ev) -> str:
    if _is_segment(ev) and ev.payload:
        asc = "".join(_ascii(b) for b in ev.payload[:16])
        return f"{ev.label} '{asc}'"
    return ev.label


def _flags(ev) -> str:
    return flags_str(ev.flags) if _is_segment(ev) else ""


def _endpoints(ev) -> str:
    if _is_flow(ev):
        return f"{ev.src}:{ev.sport}>{ev.dst}:{ev.dport}"
    return ""


def _data_hex(ev) -> str:
    if not _is_segment(ev) or not ev.payload:
        return ""
    head = " ".join(f"{b:02X}" for b in ev.payload[:_HEX_PREFIX])
    if len(ev.payload) > _HEX_PREFIX:
        head += f" …+{len(ev.payload) - _HEX_PREFIX}B"
    return head


register_presentation(Presentation(
    protocol="tcp",
    kind_cn={"tcp.segment": "TCP 段", "tcp.flow": "TCP 流"},
    detail_fn=_detail,
    event_fields=("sport", "dport", "seq", "ack", "flags", "window", "urgent",
                  "checksum", "checksum_ok", "data_offset", "options_len",
                  "payload",
                  # tcp.flow 汇总事件字段（共用族字段契约）
                  "src", "dst", "segments", "bytes_total", "retransmits",
                  "syn", "fin", "rst"),
    csv_columns=(
        ("tcp_endpoints", _endpoints),
        ("tcp_sport", lambda ev: ev.sport if _is_segment(ev) else ""),
        ("tcp_dport", lambda ev: ev.dport if _is_segment(ev) else ""),
        ("tcp_seq", lambda ev: ev.seq if _is_segment(ev) else ""),
        ("tcp_ackn", lambda ev: ev.ack if _is_segment(ev) and ev.flags & 0x10 else ""),
        ("tcp_flags", _flags),
        ("tcp_win", lambda ev: ev.window if _is_segment(ev) else ""),
        ("tcp_data_hex", _data_hex),
    ),
    preview_kinds=("tcp.segment", "tcp.flow"),
))
