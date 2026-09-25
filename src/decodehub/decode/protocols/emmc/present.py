"""eMMC 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。

CSV 列名在全并集内独特（先到先得去重，ADR-026）：cmd_index / arg /
resp_word / bus_width / blk_bytes / blk_hex / wr_status。
"""

from __future__ import annotations

from .events import EmmcEvent
from ...presentation import Presentation, register_presentation


def _hex_bytes(data: list[int]) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _cell(kind: str, want: str):
    def fn(ev: EmmcEvent):
        if ev.kind != want:
            return ""
        if kind == "arg":
            return f"0x{ev.arg:08X}"
        if kind == "resp_word":
            return "" if ev.word is None else f"0x{ev.word:08X}"
        if kind == "blk_hex":
            return _hex_bytes(ev.data_bytes)
        if kind == "wr_status":
            return ev.status or "-"
        return getattr(ev, kind)
    return fn


def _cell_bytes():
    def fn(ev: EmmcEvent):
        return len(ev.data_bytes) if ev.kind == "emmc.data" else ""
    return fn


register_presentation(Presentation(
    protocol="emmc",
    kind_cn={"emmc.cmd": "eMMC", "emmc.resp": "eMMC·应答", "emmc.data": "eMMC·数据",
             "emmc.busy": "eMMC·忙", "emmc.warn": "eMMC!"},
    detail_fn=lambda ev: ev.label,
    event_fields=("index", "arg", "word", "is_long", "crc_ok", "direction",
                  "width", "data_bytes", "status", "block_no", "clocks"),
    csv_columns=(
        ("cmd_index", _cell("index", "emmc.cmd")),
        ("arg", _cell("arg", "emmc.cmd")),
        ("resp_word", _cell("resp_word", "emmc.resp")),
        ("bus_width", _cell("width", "emmc.data")),
        ("blk_bytes", _cell_bytes()),
        ("blk_hex", _cell("blk_hex", "emmc.data")),
        ("wr_status", _cell("wr_status", "emmc.data")),
    ),
    shared_csv_columns=("cmd_index",),  # 与 sdio 同语义共用
    preview_kinds=("emmc.cmd", "emmc.resp", "emmc.data"),
))


def _cell_bytes():
    def fn(ev: EmmcEvent):
        return len(ev.data_bytes) if ev.kind == "emmc.data" else ""
    return fn
