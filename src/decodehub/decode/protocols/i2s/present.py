"""I2S 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import I2sEvent
from ...presentation import Presentation, register_presentation


def _is_word(ev: I2sEvent) -> bool:
    return ev.kind == "i2s.word"


def _channel(ev: I2sEvent) -> str:
    if not _is_word(ev) or ev.left is None:
        return ""
    return "L" if ev.left else "R"


def _value(ev: I2sEvent) -> str:
    if not _is_word(ev) or ev.value is None:
        return ""
    return f"0x{ev.value:X}"


register_presentation(Presentation(
    protocol="i2s",
    kind_cn={"i2s.word": "I2S·词", "i2s.warn": "I2S!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("left", "value", "word_bits", "slot_bits"),
    csv_columns=(
        ("channel", _channel),
        ("value", _value),
        ("word_bits", lambda ev: ev.word_bits if _is_word(ev) else ""),
        ("slot_bits", lambda ev: ev.slot_bits if _is_word(ev) else ""),
    ),
    shared_csv_columns=("word_bits",),  # 与 spi 同语义共用
    preview_kinds=("i2s.word",),
))
