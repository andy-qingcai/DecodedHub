"""USB 1.1 位级辅助：线状态 / NRZI / 位填充 / CRC5 / CRC16（协议事实见 README.md）。

线状态用 ``speed`` 极性映射后的抽象态表示：J（空闲）、K、SE0（复位/EOP）、
SE1（非法）。NRZI：0 翻转 J↔K、1 保持，空闲 J；位填充：PID..CRC 域内
6 连 1 后插一颗 0（SYNC 与 EOP 不填充）。CRC 均以**线上位序**逐位计算，
上线值为取反后的余数、MSB 先行发送。
"""

from __future__ import annotations

# 抽象线状态（speed 极性映射后；编码/解码共用）
J, K, SE0, SE1 = 0, 1, 2, 3

NOMINAL_BIT_T = {"fs": 1.0 / 12e6, "ls": 1.0 / 1.5e6}

# PID<3:0> → 助记名；PID<7:4> = 反码（USB 1.1 spec 表 8-1，LSB 先行上线）
PID_NIBBLE = {
    "OUT": 0x1, "ACK": 0x2, "DATA0": 0x3, "SOF": 0x5, "IN": 0x9,
    "NYET": 0x6, "DATA2": 0x7, "DATA1": 0xB, "SETUP": 0xD, "MDATA": 0xF,
    "NAK": 0xA, "STALL": 0xE, "PRE": 0xC,
}
PID_NAMES = {v: k for k, v in PID_NIBBLE.items()}

TOKEN_PIDS = ("IN", "OUT", "SETUP")
DATA_PIDS = ("DATA0", "DATA1", "DATA2", "MDATA")
HANDSHAKE_PIDS = ("ACK", "NAK", "STALL", "NYET", "PRE")


def pid_class(name: str | None) -> str | None:
    """PID 助记名 → 包类别（token/sof/data/handshake）；不可识别返回 None。"""
    if name in TOKEN_PIDS:
        return "token"
    if name == "SOF":
        return "sof"
    if name in DATA_PIDS:
        return "data"
    if name in HANDSHAKE_PIDS:
        return "handshake"
    return None


def levels_to_state(dp: int, dm: int, fs: bool) -> int:
    """差分电平 (D+, D−) → 抽象线状态。FS：J = D+ 高；LS：J = D− 高。"""
    if dp == dm:
        return SE0 if dp == 0 else SE1
    dp_is_j = (dp == 1) if fs else (dp == 0)
    return J if dp_is_j else K


def line_levels(state: int, fs: bool) -> tuple[int, int]:
    """抽象线状态 → 差分电平 (D+, D−)。"""
    if state == SE0:
        return (0, 0)
    if state == SE1:
        return (1, 1)
    dp_high = (state == J) if fs else (state == K)
    return (1, 0) if dp_high else (0, 1)


def crc5(bits) -> int:
    """USB CRC-5 余数（poly x⁵+x²+1 = 0x05，init 0x1F，无反射；bits 为线上位序）。

    上线值 = ~余数 & 0x1F，MSB 先行（bit4 最先）——token/SOF 保护域共 11 位。
    """
    crc = 0x1F
    for b in bits:
        fb = ((crc >> 4) & 1) ^ (b & 1)
        crc = (crc << 1) & 0x1F
        if fb:
            crc ^= 0x05
    return crc


def crc16(bits) -> int:
    """USB CRC-16 余数（poly x¹⁶+x¹⁵+x²+1，反射实现 0xA001，init 0xFFFF）。

    bits 为线上位序（每字节 LSB 先行）——逐位反射处理与按字节查表等价。
    上线值 = ~余数 & 0xFFFF，MSB 先行（bit15 最先）。
    """
    crc = 0xFFFF
    for b in bits:
        if (crc ^ (b & 1)) & 1:
            crc = (crc >> 1) ^ 0xA001
        else:
            crc >>= 1
    return crc


def msb_bits(value: int, width: int) -> list[int]:
    """整数 → 定宽位列表，MSB 先行（CRC 域上线次序）。"""
    return [(value >> k) & 1 for k in range(width - 1, -1, -1)]


def lsb_bits(value: int, width: int) -> list[int]:
    """整数 → 定宽位列表，LSB 先行（PID/PID 反码/addr/endp/frame/数据字节上线次序）。"""
    return [(value >> k) & 1 for k in range(width)]


def lsb_val(bits, lo: int = 0, hi: int | None = None) -> int:
    """位列表切片 [lo:hi]（LSB 先行）→ 整数。"""
    v = 0
    for k, b in enumerate(bits[lo:hi]):
        v |= (b & 1) << k
    return v


def msb_val(bits, lo: int = 0, hi: int | None = None) -> int:
    """位列表切片 [lo:hi]（MSB 先行）→ 整数（CRC 域接收值重组）。"""
    v = 0
    for b in bits[lo:hi]:
        v = (v << 1) | (b & 1)
    return v
