"""1-Wire 事件类型（swd/can 先例：单类多 kind，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class OnewireEvent(DecodedEvent):
    """onewire.reset / onewire.byte / onewire.rom 共用载体。

    onewire.reset：presence / low_s 有值，其余语义字段为缺省；
    onewire.byte：value + bits（线序 8 位）+ direction（write/read/search）；
    onewire.rom：rom/family/serial + bits（Match/Read ROM 为 64 位线序位流，
    Search ROM 为 64×3 位三元组流，ROM ID 从每三元组首位恢复）。
    """

    value: int = 0            # byte：时隙字节值（LSB 先行打包）；rom：64 位 ROM ID
    bits: list[int] = field(default_factory=list)  # 线序位流（byte=8 位；rom=64/192 位）
    direction: str = ""       # write / read / search（命令上下文推断）
    presence: bool = False    # onewire.reset：presence 有无
    low_s: float = 0.0        # onewire.reset：复位低电平宽度（秒）
    rom: int = 0              # onewire.rom：64 位 ROM ID（LSB 先行打包）
    family: int = 0           # onewire.rom：family 码（低 8 位）
    serial: int = 0           # onewire.rom：48 位序列号
