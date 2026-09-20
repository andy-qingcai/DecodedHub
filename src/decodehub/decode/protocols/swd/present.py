"""SWD 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import SwdEvent
from ...presentation import Presentation, register_presentation


def _is_transfer(ev: SwdEvent) -> bool:
    return ev.kind == "swd.transfer"


register_presentation(Presentation(
    protocol="swd",
    kind_cn={"swd.transfer": "SWD", "swd.reset": "SWD·复位",
             "swd.jtag_to_swd": "SWD·JTAG切换", "swd.warn": "SWD!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("apndp", "rnw", "addr", "ack", "data", "clocks"),
    csv_columns=(
        ("apndp", lambda ev: ("AP" if ev.apndp else "DP") if _is_transfer(ev) else ""),
        ("rnw", lambda ev: ("R" if ev.rnw else "W") if _is_transfer(ev) else ""),
        ("addr", lambda ev: f"0x{ev.addr:X}" if _is_transfer(ev) else ""),
        ("ack", lambda ev: ev.ack.upper() if _is_transfer(ev) else ""),
        ("data", lambda ev: (f"0x{ev.data:08X}" if ev.data is not None else "")
         if _is_transfer(ev) else ""),
    ),
    preview_kinds=("swd.transfer", "swd.reset"),
))
