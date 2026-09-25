"""USB 1.1 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。

CSV 专有列一律 ``usb_`` 前缀（全协议并集内独特；i3c 已占用裸名 ``pid``）。
"""

from __future__ import annotations

from .events import Usb11Event
from ...presentation import Presentation, register_presentation


def _hex_bytes(ev: Usb11Event) -> str:
    return " ".join(f"{b:02X}" for b in ev.data_bytes)


def _crc(ev: Usb11Event):
    if ev.kind == "usb11.handshake" or ev.crc_ok is None:
        return ""
    return "OK" if ev.crc_ok else "ERR"


register_presentation(Presentation(
    protocol="usb11",
    kind_cn={"usb11.token": "USB·令牌", "usb11.sof": "USB·SOF",
             "usb11.data": "USB·数据", "usb11.handshake": "USB·握手",
             "usb11.warn": "USB!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("pid", "pid_byte", "addr", "endp", "frame", "data_bytes",
                  "crc_ok"),
    csv_columns=(
        ("usb_pid", lambda ev: ev.pid),
        ("usb_addr", lambda ev: ev.addr if ev.kind == "usb11.token" else ""),
        ("usb_endp", lambda ev: ev.endp if ev.kind == "usb11.token" else ""),
        ("usb_frame", lambda ev: ev.frame if ev.kind == "usb11.sof" else ""),
        ("usb_data", lambda ev: _hex_bytes(ev) if ev.kind == "usb11.data" else ""),
        ("usb_crc", _crc),
    ),
    preview_kinds=("usb11.token", "usb11.sof", "usb11.data", "usb11.handshake"),
))
