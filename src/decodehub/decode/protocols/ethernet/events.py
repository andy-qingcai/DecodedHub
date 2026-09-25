"""Ethernet 事件类型（can 先例：单类多 kind，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class EthernetEvent(DecodedEvent):
    """ethernet.frame / ethernet.warn 共用载体。

    ethernet.frame 携带完整 MAC 帧语义（dst/src/EtherType-or-Length/VLAN/
    payload/FCS 校验）；ethernet.warn 用于无法成帧的信号段（毛刺、链路脉冲、
    位时钟恢复失败的残余）。
    """

    dst_mac: int = 0          # 目的 MAC（6 字节大端整数；呈现为 XX:XX:… 冒号十六进制）
    src_mac: int = 0          # 源 MAC（同上）
    frame_len: int = 0        # 线上帧总字节数（dst..FCS；runt/giant 判定基准）
    t_or_l: int = 0           # 头部 Type-or-Length 原始 16 位值
    llc: bool = False         # True = 长度域（≤1500）→ 802.3 LLC 帧
    length: int = 0           # llc 帧声明的数据长度（非 llc 恒 0）
    ethertype: int = 0        # 解析后的 EtherType（VLAN tag 后移；llc 帧恒 0）
    vlan: bool = False        # 0x8100 单 VLAN tag（仅支持单层，见 README）
    vid: int = 0              # VLAN id（vlan=False 恒 0）
    payload: list[int] = field(default_factory=list)
    padded: bool = False      # 存在填充字节（见 README「事件」小节的判定规则）
    fcs_ok: bool | None = True  # CRC-32 校验；None = 未校验（runt 帧结构不可信）
