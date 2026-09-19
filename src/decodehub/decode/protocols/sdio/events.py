"""SDIO 事件类型。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class SdioEvent(DecodedEvent):
    """sdio.command / sdio.response / sdio.warn 共用载体（swd 先例：单类多 kind）。"""

    index: int = 0              # [45:40] 命令/响应索引（R2/R3/R4 该字段为保留 63）
    arg: int = 0                # [39:8] 32 位参数/状态字
    rtype: str = ""             # r1/r2/r3/r4/r5/r6/r7（仅响应）
    rca: int | None = None      # R6：arg[31:16] 新发布的卡地址
    flags: int | None = None    # R5：arg[15:8] 响应标志字节（COM_CRC_ERROR 等）
    payload: int | None = None  # R2：120 位 CID/CSD 内容（不含内部 CRC7）
    crc_ok: bool | None = None  # None = 该类型无 CRC 保护（R3/R4 保留位）
