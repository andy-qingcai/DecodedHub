"""USB 1.1 事件类型（单类多 kind，can/spi 先例：共用载体按 kind 取用字段）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class Usb11Event(DecodedEvent):
    """usb11.token / usb11.sof / usb11.data / usb11.handshake / usb11.warn 共用载体。

    token：addr/endp；sof：frame；data：data_bytes + crc_ok；handshake：仅 PID；
    warn：不可归类或未完成 PID 的残包（se1 / pid / truncated）。
    """

    pid: str = ""               # PID 助记名（IN/OUT/SETUP/SOF/DATA0/DATA1/DATA2/MDATA/ACK/NAK/STALL/NYET/PRE）
    pid_byte: int = 0           # 线上 8 位 PID 字节（低半字节 = PID，高半字节 = 反码）
    addr: int | None = None     # token：7 位设备地址
    endp: int | None = None     # token：4 位端点号
    frame: int | None = None    # SOF：11 位帧号
    data_bytes: list[int] = field(default_factory=list)  # data：负载字节（线上 LSB 先行还原）
    crc_ok: bool | None = None  # CRC5/CRC16 校验结果；无 CRC 域（handshake）或未完成校验为 None
