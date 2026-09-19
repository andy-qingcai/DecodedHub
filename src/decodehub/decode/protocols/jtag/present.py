"""JTAG 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import JtagEvent
from ...presentation import Presentation, register_presentation


def _is_scan(ev: JtagEvent) -> bool:
    return ev.kind in ("jtag.ir_scan", "jtag.dr_scan")


def _bits_str(bits: list[int] | None) -> str:
    return "".join(str(b) for b in bits) if bits is not None else ""


register_presentation(Presentation(
    protocol="jtag",
    kind_cn={"jtag.reset": "JTAG·复位", "jtag.ir_scan": "JTAG·IR",
             "jtag.dr_scan": "JTAG·DR", "jtag.warn": "JTAG!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("reg", "length", "tdi", "tdo", "tdi_bits", "tdo_bits"),
    csv_columns=(
        ("jtag_reg", lambda ev: ev.reg.upper() if _is_scan(ev) else ""),
        ("shift_len", lambda ev: ev.length if _is_scan(ev) else ""),
        ("tdi_val", lambda ev: f"0x{ev.tdi:X}" if _is_scan(ev) else ""),
        ("tdo_val", lambda ev: (f"0x{ev.tdo:X}" if ev.tdo is not None else "")
         if _is_scan(ev) else ""),
        ("tdi_bits", lambda ev: _bits_str(ev.tdi_bits) if _is_scan(ev) else ""),
        ("tdo_bits", lambda ev: _bits_str(ev.tdo_bits)
         if _is_scan(ev) and ev.tdo_bits is not None else ""),
    ),
    preview_kinds=("jtag.reset", "jtag.ir_scan", "jtag.dr_scan"),
))
