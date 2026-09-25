"""SMBus 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import SmbusEvent
from ...presentation import Presentation, ascii_byte as _ascii, register_presentation

_HEX_PREFIX = 16  # CSV 数据列最多展示前 16 字节（block 载荷不整格倾倒）


def _is_txn(ev: SmbusEvent) -> bool:
    return ev.kind == "smbus.transaction"


def _detail(ev: SmbusEvent) -> str:
    if not _is_txn(ev) or not ev.data:
        return ev.label
    asc = "".join(_ascii(b) for b in ev.data[:16])
    return f"{ev.label} '{asc}'"


def _data_hex(ev: SmbusEvent) -> str:
    if not _is_txn(ev) or not ev.data:
        return ""
    head = " ".join(f"{b:02X}" for b in ev.data[:_HEX_PREFIX])
    if len(ev.data) > _HEX_PREFIX:
        head += f" …+{len(ev.data) - _HEX_PREFIX}B"
    return head


register_presentation(Presentation(
    protocol="smbus",
    kind_cn={"smbus.transaction": "SMBus·事务"},
    detail_fn=_detail,
    event_fields=("op", "addr", "command", "data", "pec_ok"),
    csv_columns=(
        ("smbus_op", lambda ev: ev.op or ""),
        ("smbus_addr", lambda ev: f"0x{ev.addr:02X}" if _is_txn(ev) and ev.addr is not None else ""),
        ("smbus_cmd", lambda ev: f"0x{ev.command:02X}" if _is_txn(ev) and ev.command is not None else ""),
        ("smbus_pec", lambda ev: ("" if ev.pec_ok is None else ("OK" if ev.pec_ok else "BAD"))
            if _is_txn(ev) else ""),
        ("smbus_data_hex", _data_hex),
    ),
    preview_kinds=("smbus.transaction",),
))
