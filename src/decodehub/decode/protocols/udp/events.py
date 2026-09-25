"""UDP 事件类型（单类单 kind，can 先例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class UdpEvent(DecodedEvent):
    """udp.datagram 事件载体：一个 UDP 数据报的头部语义 + payload。

    上游契约（ADR-027 分层链）：由 ``ipv4.packet``（protocol==17）事件的
    payload 字节解析而来；伪头校验和使用其 src/dst 地址；t_start/t_end
    继承上游包事件。
    """

    sport: int = 0                # 源端口
    dport: int = 0                # 目的端口
    length: int = 0               # 头部声明的数据报总长（含 8 字节头）
    checksum: int = 0             # 校验和字段原始 16 位值（0x0000=发送方未计算）
    checksum_ok: bool | None = None  # None=未计算(0x0000)或未校验；False=不符（udp_checksum）
    payload: list[int] = field(default_factory=list)
    padded: bool = False          # 声明长度之外的尾随字节（被剔除）
