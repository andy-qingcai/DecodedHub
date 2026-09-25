"""WS2812 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。

CSV 列名在全并集内独特（先到先得去重，ADR-026）：
ws2812_index / ws2812_r / ws2812_g / ws2812_b / ws2812_w / ws2812_bits。
"""

from __future__ import annotations

from .events import Ws2812Event
from ...presentation import Presentation, register_presentation


def _px(kind: str):
    def fn(ev: Ws2812Event):
        if ev.kind != "ws2812.pixel":
            return ""
        return getattr(ev, kind)
    return fn


def _w(ev: Ws2812Event):
    if ev.kind != "ws2812.pixel" or ev.w is None:
        return ""
    return ev.w


register_presentation(Presentation(
    protocol="ws2812",
    kind_cn={"ws2812.pixel": "WS2812·像素", "ws2812.reset": "WS2812·复位"},
    detail_fn=lambda ev: ev.label,
    event_fields=("index", "r", "g", "b", "w", "bits", "value"),
    csv_columns=(
        ("ws2812_index", _px("index")),
        ("ws2812_r", _px("r")),
        ("ws2812_g", _px("g")),
        ("ws2812_b", _px("b")),
        ("ws2812_w", _w),
        ("ws2812_bits", _px("bits")),
    ),
    preview_kinds=("ws2812.pixel",),
))
