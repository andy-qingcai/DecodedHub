"""TCP 事件类型（单类多 kind，can 先例；流汇总共用 TcpFlowEvent，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class TcpEvent(DecodedEvent):
    """tcp.segment 事件载体：一个 TCP 段的头部语义 + payload。

    上游契约（ADR-027 分层链）：由 ``ipv4.packet``（protocol==6）事件的
    payload 字节解析而来；伪头校验和使用其 src/dst 地址；t_start/t_end
    继承上游包事件。
    """

    sport: int = 0                # 源端口
    dport: int = 0                # 目的端口
    seq: int = 0                  # 序号（u32）
    ack: int = 0                  # 确认号（u32）
    flags: int = 0                # 标志位集（FIN/SYN/RST/PSH/ACK/URG/ECE/CWR 各 1 位）
    window: int = 0               # 接收窗口
    urgent: int = 0               # 紧急指针
    checksum: int = 0             # 校验和字段原始 16 位值
    checksum_ok: bool | None = True  # False=不符（tcp_checksum，含伪头）；None=未校验
    data_offset: int = 0          # 数据偏移（32 位字数；5..15）
    options_len: int = 0          # 选项字节数（不逐项解析，README 声明）
    payload: list[int] = field(default_factory=list)


@dataclass
class TcpFlowEvent(DecodedEvent):
    """tcp.flow 汇总事件：按 (src, sport, dst, dport) 方向四元组聚合（可选，见 README）。"""

    src: str = ""                 # 流源地址
    sport: int = 0
    dst: str = ""                 # 流目的地址
    dport: int = 0
    segments: int = 0             # 段数
    bytes_total: int = 0          # payload 字节总数
    retransmits: int = 0          # seq 回退（疑似重传/乱序）段数
    syn: bool = False             # 流中出现过 SYN
    fin: bool = False             # 流中出现过 FIN
    rst: bool = False             # 流中出现过 RST
