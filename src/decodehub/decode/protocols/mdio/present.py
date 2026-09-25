"""MDIO 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。

CSV 列名在全并集内独特且带 ``mdio_`` 前缀（先到先得去重，ADR-026）：mdio_op /
mdio_phyad / mdio_regad / mdio_prtad / mdio_devad / mdio_data / mdio_ta /
mdio_preamble。
"""

from __future__ import annotations

from .events import MdioEvent
from ...presentation import Presentation, register_presentation


def _is_transfer(ev: MdioEvent) -> bool:
    return ev.kind == "mdio.transfer"


def _addr(value: int | None) -> str:
    return "" if value is None else f"0x{value:02X}"


register_presentation(Presentation(
    protocol="mdio",
    kind_cn={"mdio.transfer": "MDIO", "mdio.warn": "MDIO!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("clause", "op", "phyad", "regad", "prtad", "devad", "data",
                  "preamble_len", "ta"),
    csv_columns=(
        ("mdio_op", lambda ev: ev.op if _is_transfer(ev) else ""),
        ("mdio_phyad", lambda ev: _addr(ev.phyad)
         if _is_transfer(ev) and ev.clause == "c22" else ""),
        ("mdio_regad", lambda ev: _addr(ev.regad)
         if _is_transfer(ev) and ev.clause == "c22" else ""),
        ("mdio_prtad", lambda ev: _addr(ev.prtad)
         if _is_transfer(ev) and ev.clause == "c45" else ""),
        ("mdio_devad", lambda ev: _addr(ev.devad)
         if _is_transfer(ev) and ev.clause == "c45" else ""),
        ("mdio_data", lambda ev: (f"0x{ev.data:04X}" if ev.data is not None else "")
         if _is_transfer(ev) else ""),
        ("mdio_ta", lambda ev: ev.ta if _is_transfer(ev) else ""),
        ("mdio_preamble", lambda ev: str(ev.preamble_len) if _is_transfer(ev) else ""),
    ),
    preview_kinds=("mdio.transfer",),
))
