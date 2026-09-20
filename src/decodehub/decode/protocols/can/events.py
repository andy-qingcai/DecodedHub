"""CAN 事件类型（原集中于 decode/events.py 的协议迁出惯例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class CanEvent(DecodedEvent):
    """can.frame / can.warn 共用载体（spi 先例：单类多 kind）。

    can.frame 携带完整帧语义；can.warn 用于作废帧（标识符未解出）、
    CAN FD 帧跳过与帧间隔显性位（error/overload flag）。
    """

    fmt: str = ""            # "std"（11 位 ID）/ "ext"（29 位 ID）
    identifier: int = 0      # 报文标识符
    remote: bool = False     # RTR=1 远程帧（无数据段）
    dlc: int = 0
    data_bytes: list[int] = field(default_factory=list)
    acked: bool = False      # ACK 槽被拉显性（总线上有节点应答）
    crc_ok: bool = True      # CRC-15 校验结果（帧作废时为 False = 未完成校验）
