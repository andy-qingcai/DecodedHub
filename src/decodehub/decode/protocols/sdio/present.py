"""SDIO 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import SdioEvent
from ...presentation import Presentation, register_presentation


def _is_frame(ev: SdioEvent) -> bool:
    return ev.kind in ("sdio.command", "sdio.response")


register_presentation(Presentation(
    protocol="sdio",
    kind_cn={"sdio.command": "SDIO命令", "sdio.response": "SDIO响应",
             "sdio.warn": "SDIO!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("index", "arg", "rtype", "rca", "flags", "payload", "crc_ok"),
    csv_columns=(
        ("cmd_index", lambda ev: f"CMD{ev.index}" if ev.kind == "sdio.command" else ""),
        ("argument", lambda ev: f"0x{ev.arg:08X}" if _is_frame(ev) else ""),
        ("resp_type", lambda ev: ev.rtype.upper() if ev.kind == "sdio.response" else ""),
        ("rca", lambda ev: f"0x{ev.rca:04X}" if ev.rca is not None else ""),
        ("flags", lambda ev: f"0x{ev.flags:02X}" if ev.flags is not None else ""),
        ("crc_ok", lambda ev: ("OK" if ev.crc_ok else "BAD")
         if _is_frame(ev) and ev.crc_ok is not None else ""),
        ("payload_hex", lambda ev: f"0x{ev.payload:030X}"
         if ev.payload is not None else ""),
    ),
    shared_csv_columns=("cmd_index",),  # 与 emmc 同语义共用
    preview_kinds=("sdio.command", "sdio.response"),
))
