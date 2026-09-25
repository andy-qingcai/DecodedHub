"""LIN 事件类型（单类多 kind，spi/can 先例）。

- ``lin.frame``：一整个 LIN 帧（break..checksum），携带完整帧语义；
- ``lin.break``：帧头 break（细粒度标注，供时序图锚定 header 起点，i2c 双轨先例）；
- ``lin.warn``：坏帧作废（sync 非法 / 头截断等未解出帧 ID 的情形）。

解码错误是事件字段而非异常（ADR-004）。
"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class LinEvent(DecodedEvent):
    """lin.frame / lin.break / lin.warn 共用载体。

    pid         线上原始 PID 字节（6 位 ID + P0/P1 奇偶位）；break/warn 事件为 0
    id          6 位帧 ID（PID 低 6 位）
    parity_ok   PID 奇偶位核对结果（P0/P1 均核对）
    data        数据段（实际收到的 0–8 字节；帧内长度上层约定，解码照实记录）
    checksum    线上收到的校验和字节（未收到 = -1）
    checksum_ok 校验和核对结果（不符或未完成 = False）
    enhanced    本帧校验和模式（True = enhanced 从 PID 起；False = classic 仅 data）
    """

    pid: int = 0
    id: int = 0
    parity_ok: bool = True
    data: bytes = b""
    checksum: int = -1
    checksum_ok: bool = True
    enhanced: bool = False
