"""SMBus 事件类型（单类多 kind，can/ethernet 先例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class SmbusEvent(DecodedEvent):
    """smbus.transaction 事件载体（i2c.transfer 的上层语义重构）。

    op      操作名（pec.py ALL_OPS 词表）；无法按 SMBus 语法解释时为 None
            （此时 errors 携带 unsupported/block_len/pec 等，字节照实呈现）。
    addr    7-bit 从机地址（SMBus 2.0 仅 7-bit；10-bit i2c 传输 → unsupported）。
    command 首字节命令码；receive_byte 无 command（None）。
    data    数据载荷（线上序：word 低字节在前；process_call = [写2, 读2]；
            block = count 之后的 N 字节；不含 command/PEC）。
    pec_ok  True = 尾部 PEC 存在且 CRC-8 校验通过；False = 按 PEC 解读但校验
            不符（errors 携带 "pec"）；None = 无 PEC / pec=off / 未判定。
    """

    op: str | None = None
    addr: int | None = None
    command: int | None = None
    data: list[int] = field(default_factory=list)
    pec_ok: bool | None = None
