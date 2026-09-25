"""1-Wire 呈现约定（ADR-013）：kind 中文名 / 表格内容列 / CSV 专有列。"""

from __future__ import annotations

from .events import OnewireEvent
from ...presentation import Presentation, register_presentation


def _dir(ev: OnewireEvent) -> str:
    return ev.direction or ""


def _value(ev: OnewireEvent) -> str:
    return f"0x{ev.value:02X}" if ev.kind == "onewire.byte" else ""


def _rom(ev: OnewireEvent) -> str:
    return f"0x{ev.rom:016X}" if ev.kind == "onewire.rom" else ""


def _presence(ev: OnewireEvent) -> str:
    if ev.kind != "onewire.reset":
        return ""
    return "Y" if ev.presence else "N"


register_presentation(Presentation(
    protocol="onewire",
    kind_cn={"onewire.reset": "1W·复位", "onewire.byte": "1W", "onewire.rom": "1W·ROM"},
    detail_fn=lambda ev: ev.label,
    event_fields=("value", "bits", "direction", "presence", "low_s",
                  "rom", "family", "serial"),
    csv_columns=(("onewire_dir", _dir), ("onewire_value", _value),
                 ("onewire_rom", _rom), ("onewire_presence", _presence)),
    preview_kinds=("onewire.reset", "onewire.byte", "onewire.rom"),
))
