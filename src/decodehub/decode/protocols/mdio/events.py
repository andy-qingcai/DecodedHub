"""MDIO 事件类型（协议事件迁出惯例，ADR-026：事件定义在 protocols/<p>/events.py）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class MdioEvent(DecodedEvent):
    """mdio.transfer / mdio.warn 共用载体（spi/swd 先例：单类多 kind）。

    transfer 帧携带 clause/op/地址/data；Clause 45 的 address 帧（帧型指针
    写入）与数据帧同为 mdio.transfer，以 ``op`` 字段区分（"address" 消费方
    与其后同 PRTAD/DEVAD 的 read/write 数据帧配对）。warn 携带错误码与原文
    位置（st / op / truncated），地址字段保持缺省。
    """

    clause: str = ""          # "c22"（Clause 22）/ "c45"（Clause 45）；warn 可为 ""
    op: str = ""              # c22: read/write；c45: address/write/read/postread
    phyad: int | None = None  # Clause 22 PHYAD[4:0]
    regad: int | None = None  # Clause 22 REGAD[4:0]
    prtad: int | None = None  # Clause 45 PRTAD[4:0]
    devad: int | None = None  # Clause 45 DEVAD[4:0]
    data: int | None = None   # 16 位数据字（截断/未完成时 None）
    preamble_len: int = 0     # ST 首位 0 之前连续 1 的采样时钟数（状态机精确计数）
    ta: str = ""              # 主机驱动帧：采到的两位（规范 "10"）；读类帧："z"（Z 两周期）
