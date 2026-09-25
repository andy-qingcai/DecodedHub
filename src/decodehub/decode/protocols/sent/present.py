"""SENT 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import SentEvent
from ...presentation import Presentation, register_presentation


def _detail(ev: SentEvent) -> str:
    return ev.label


def _is_frame(ev: SentEvent) -> bool:
    return ev.kind == "sent.frame"


def _is_nibble(ev: SentEvent) -> bool:
    return ev.kind == "sent.nibble"


register_presentation(Presentation(
    protocol="sent",
    kind_cn={"sent.frame": "SENT", "sent.nibble": "SENT·N", "sent.warn": "SENT!"},
    detail_fn=_detail,
    event_fields=("index", "value", "ticks", "status", "data", "crc", "crc_ok", "pause"),
    csv_columns=(
        ("sent_status", lambda ev: ev.status if _is_frame(ev) else ""),
        ("sent_data24", lambda ev: f"0x{ev.data:06X}" if _is_frame(ev) else ""),
        ("sent_crc", lambda ev: f"0x{ev.crc:X}" if _is_frame(ev) else ""),
        ("sent_crc_ok", lambda ev: ("OK" if ev.crc_ok else "BAD") if _is_frame(ev) else ""),
        ("sent_pause", lambda ev: "P" if (_is_frame(ev) and ev.pause) else ""),
        ("sent_nib", lambda ev: f"0x{ev.value:X}" if _is_nibble(ev) else ""),
        ("sent_ticks", lambda ev: f"{ev.ticks:.1f}" if _is_nibble(ev) else ""),
    ),
    preview_kinds=("sent.frame",),
))
