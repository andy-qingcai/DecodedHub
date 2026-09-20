"""CAN 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import CanEvent
from ...presentation import Presentation, register_presentation


def _is_frame(ev: CanEvent) -> bool:
    return ev.kind == "can.frame"


def _hex_bytes(ev: CanEvent) -> str:
    return " ".join(f"{b:02X}" for b in ev.data_bytes)


register_presentation(Presentation(
    protocol="can",
    kind_cn={"can.frame": "CAN", "can.warn": "CAN!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("fmt", "identifier", "remote", "dlc", "data_bytes",
                  "acked", "crc_ok", "fd", "brs", "esi"),
    csv_columns=(
        ("identifier", lambda ev: f"0x{ev.identifier:X}" if _is_frame(ev) else ""),
        ("remote", lambda ev: ("RTR" if ev.remote else "DATA") if _is_frame(ev) else ""),
        ("dlc", lambda ev: ev.dlc if _is_frame(ev) else ""),
        ("brs", lambda ev: ("BRS" if ev.brs else "FD" if ev.fd else "")
         if _is_frame(ev) else ""),
        ("acked", lambda ev: ("ACK" if ev.acked else "-") if _is_frame(ev) else ""),
        ("data_hex", lambda ev: _hex_bytes(ev) if _is_frame(ev) else ""),
    ),
    preview_kinds=("can.frame",),
))
