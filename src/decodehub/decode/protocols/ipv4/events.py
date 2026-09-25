"""IPv4 事件类型（can/ethernet 先例：单类多 kind，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class Ipv4Event(DecodedEvent):
    """ipv4.packet 事件载体：一个 IPv4 包的头部语义 + 传输层 payload。

    上游契约（ADR-027 分层链）：由 ``ethernet.frame``（ethertype==0x0800）
    的 payload 字节解析而来；t_start/t_end 继承上游帧事件。
    """

    version: int = 0            # 版本号（≠4 → errors=["unsupported_version"]）
    ihl: int = 0                # 头长（32 位字数；5..15）
    dscp: int = 0               # 差分服务码点（ToS 高 6 位）
    ecn: int = 0                # 显式拥塞通知（ToS 低 2 位）
    total_len: int = 0          # 头部声明的总长（字节，含头与选项）
    ident: int = 0              # 分片标识（16 位原样报告）
    df: bool = False            # 不分片标志
    mf: bool = False            # 还有分片标志（分片如实报告，不重组——README 声明）
    frag_offset: int = 0        # 分片偏移（换算为字节；线上值 ×8）
    ttl: int = 0                # 生存时间
    protocol: int = 0           # 上层协议号（6=TCP、17=UDP、1=ICMP …）
    checksum: int = 0           # 头校验和字段原始 16 位值
    checksum_ok: bool | None = True  # False=不符（ip_checksum）；None=结构不可信未校验
    src: str = ""               # 源地址（点分十进制）
    dst: str = ""               # 目的地址（点分十进制）
    options_len: int = 0        # 选项字节数（不逐项解析，README 声明）
    payload: list[int] = field(default_factory=list)  # 传输层字节（按 total_len 裁剪）
    padded: bool = False        # total_len 之外的字节（以太网填充）已被剔除
