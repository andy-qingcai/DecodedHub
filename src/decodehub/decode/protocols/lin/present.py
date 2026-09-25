"""LIN 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。

CSV 专有列一律 ``lin_`` 前缀（全协议并集唯一、先到先得，避免撞列）。
"""

from __future__ import annotations

from .events import LinEvent
from ...presentation import Presentation, register_presentation


def _is_frame(ev: LinEvent) -> bool:
    return ev.kind == "lin.frame"


def _hex_bytes(ev: LinEvent) -> str:
    return " ".join(f"{b:02X}" for b in ev.data)


register_presentation(Presentation(
    protocol="lin",
    kind_cn={"lin.frame": "LIN", "lin.break": "LIN-BRK", "lin.warn": "LIN!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("pid", "id", "parity_ok", "data", "checksum",
                  "checksum_ok", "enhanced"),
    csv_columns=(
        ("lin_id", lambda ev: f"0x{ev.id:02X}" if _is_frame(ev) else ""),
        ("lin_pid", lambda ev: f"0x{ev.pid:02X}" if _is_frame(ev) else ""),
        ("lin_parity", lambda ev: ("OK" if ev.parity_ok else "ERR")
         if _is_frame(ev) else ""),
        ("lin_data", lambda ev: _hex_bytes(ev) if _is_frame(ev) else ""),
        ("lin_enhanced", lambda ev: ("enhanced" if ev.enhanced else "classic")
         if _is_frame(ev) else ""),
    ),
    preview_kinds=("lin.frame",),
))
