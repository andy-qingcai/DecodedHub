"""A429 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import A429Event
from ...presentation import Presentation, register_presentation


def _is_word(ev: A429Event) -> bool:
    return ev.kind == "a429.word"


register_presentation(Presentation(
    protocol="a429",
    kind_cn={"a429.word": "A429·字", "a429.warn": "A429!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("label_id", "sdi", "data", "ssm", "parity_ok"),
    csv_columns=(
        # 列名在全协议并集内独特（先到先得去重）；label_oct 按八进制呈现
        ("label_oct", lambda ev: f"{ev.label_id:o}o" if _is_word(ev) else ""),
        ("sdi", lambda ev: ev.sdi if _is_word(ev) else ""),
        ("data19", lambda ev: f"0x{ev.data:05X}" if _is_word(ev) else ""),
        ("ssm", lambda ev: f"{ev.ssm:02b}" if _is_word(ev) else ""),
        ("par", lambda ev: ("OK" if ev.parity_ok else "ERR") if _is_word(ev) else ""),
    ),
    preview_kinds=("a429.word",),
))
