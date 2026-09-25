"""Ethernet 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import EthernetEvent
from ...presentation import Presentation, register_presentation


def _is_frame(ev: EthernetEvent) -> bool:
    return ev.kind == "ethernet.frame"


def _mac(v: int) -> str:
    return ":".join(f"{(v >> k) & 0xFF:02X}" for k in (40, 32, 24, 16, 8, 0))


_HEX_PREFIX = 16      # CSV 数据列最多展示前 16 字节（1500B 负载不整格倾倒）


def _detail(ev: EthernetEvent) -> str:
    if not _is_frame(ev):
        return ev.label
    return ev.label


def _type_col(ev: EthernetEvent) -> str:
    if not _is_frame(ev) or ev.llc:
        return ""
    return f"0x{ev.ethertype:04X}"


def _payload_hex(ev: EthernetEvent) -> str:
    if not _is_frame(ev) or not ev.payload:
        return ""
    head = " ".join(f"{b:02X}" for b in ev.payload[:_HEX_PREFIX])
    if len(ev.payload) > _HEX_PREFIX:
        head += f" …+{len(ev.payload) - _HEX_PREFIX}B"
    return head


register_presentation(Presentation(
    protocol="ethernet",
    kind_cn={"ethernet.frame": "以太网帧", "ethernet.warn": "以太网!"},
    detail_fn=_detail,
    event_fields=("dst_mac", "src_mac", "frame_len", "t_or_l", "llc", "length",
                  "ethertype", "vlan", "vid", "payload", "padded", "fcs_ok"),
    csv_columns=(
        ("dst_mac", lambda ev: _mac(ev.dst_mac) if _is_frame(ev) else ""),
        ("src_mac", lambda ev: _mac(ev.src_mac) if _is_frame(ev) else ""),
        ("etype", _type_col),
        ("vid", lambda ev: ev.vid if _is_frame(ev) and ev.vlan else ""),
        ("llc", lambda ev: ("LLC" if ev.llc else "ETH2") if _is_frame(ev) else ""),
        ("frame_len", lambda ev: ev.frame_len if _is_frame(ev) else ""),
        ("padded", lambda ev: "PAD" if _is_frame(ev) and ev.padded else ""),
        ("eth_data_hex", _payload_hex),
    ),
    preview_kinds=("ethernet.frame",),
))
