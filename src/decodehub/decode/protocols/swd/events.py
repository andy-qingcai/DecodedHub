"""SWD 事件类型（原集中于 decode/events.py 的协议迁出惯例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class SwdEvent(DecodedEvent):
    """swd.transfer / swd.reset / swd.warn 共用载体（spi 先例：单类多 kind）。"""

    apndp: int = 0            # 0 = DP 寄存器，1 = AP 寄存器
    rnw: int = 0              # 0 = 写，1 = 读
    addr: int = 0             # 寄存器字节地址（A[3:2]<<2：0x0/0x4/0x8/0xC）
    ack: str = ""             # ok / wait / fault / bad / ""（未收到应答）
    data: int | None = None   # 32 位数据字（ACK=OK 且数据相完整时）
    clocks: int = 0           # swd.reset：达到阈值时刻的连续高时钟数
