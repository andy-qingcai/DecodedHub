"""JTAG 事件类型。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class JtagEvent(DecodedEvent):
    """jtag.reset / jtag.ir_scan / jtag.dr_scan / jtag.warn 共用载体（单类多 kind）。"""

    reg: str = ""                # "ir" / "dr"（scan 事件）
    length: int = 0              # 移位位数（scan）
    tdi: int = 0                 # TDI 移入值（线上首 bit = LSB，SVF 惯例）
    tdo: int | None = None       # TDO 移出值（未配置 tdo 通道时 None）
    tdi_bits: list[int] = field(default_factory=list)   # 线序原始位
    tdo_bits: list[int] | None = None                   # 线序原始位（未采集 None）
