"""eMMC 事件类型（原集中于 decode/events.py 的协议迁出惯例，ADR-026）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class EmmcEvent(DecodedEvent):
    """emmc.cmd / emmc.resp / emmc.data / emmc.busy / emmc.warn 共用载体
    （spi/swd/can 先例：单类多 kind）。

    cmd 帧携带 index/arg；resp 帧携带 index/word（短）或 is_long +
    data_bytes=R2 寄存器内容（128 位，LSB=0 补齐）；data 块携带
    direction/width/data_bytes/status/block_no；busy 携带 clocks。
    """

    index: int = 0            # 命令/响应索引（CMD 编号；R2 无索引字段，恒 0）
    arg: int = 0              # 32 位命令参数（emmc.cmd）
    word: int | None = None   # 短响应 32 位内容（R2 长响应为 None）
    is_long: bool = False     # R2 长响应（136 位帧）
    crc_ok: bool = True       # 帧 CRC7 / 数据块每线 CRC16 的校验结果
    direction: str = ""       # emmc.data："r"（读，设备发送）/ "w"（写，主机发送）
    width: int = 0            # emmc.data：实际映射的数据线宽度 1/4/8
    data_bytes: list[int] = field(default_factory=list)
    status: str = ""          # emmc.data 写数据相状态 token："ok"/"crc"/"wrerr"
    block_no: int = 0         # emmc.data：本数据相内的块序号（从 0 起）
    clocks: int = 0           # emmc.busy：DAT0 低电平持续时钟数
