"""SMBus PEC（Packet Error Correction）——CRC-8/poly 0x07 与覆盖规则。

SMBus 2.0 §8：PEC = CRC-8（poly 0x07，初值 0x00，MSB 先行，无反射、无终值
异或），覆盖「从设备地址字节起、含 command 与全部数据字节（不含 PEC 本身）」。
组合事务（写 phase + 重复 START 读 phase）的覆盖跨越两个 phase：写地址字节 +
command +（读数据前插入）读地址字节 + 读数据。编码端（encode.py）与解码端
（decode.py）共用本模块的同一实现，保证往返自洽。
"""

from __future__ import annotations

from typing import Iterable

# 本解码器支持的操作词表（README「事件」小节成表）
WRITE_OPS = ("send_byte", "write_byte", "write_word", "block_write")
READ_OPS = ("receive_byte",)  # 纯读（无 command）
COMBINED_OPS = ("read_byte", "read_word", "process_call", "block_read")
ALL_OPS = WRITE_OPS + READ_OPS + COMBINED_OPS

SMBUS_BLOCK_MAX = 32  # SMBus 2.0：block 操作 count 字节上限


def crc8_smbus(data: Iterable[int]) -> int:
    """CRC-8，poly 0x07，初值 0x00，MSB 先行（SMBus PEC 算法）。"""
    crc = 0
    for byte in data:
        crc ^= byte & 0xFF
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def pec_coverage(addr: int, op: str, command: int | None, data: list[int]) -> list[int]:
    """一个 SMBus 事务的 PEC 覆盖字节序列（不含 PEC 本身）。

    addr: 7-bit 从机地址；写 phase 地址字节 = addr<<1，读 phase = addr<<1|1。
    data: 事务的**数据载荷**（不含 command/count/PEC）：word 为线上序
    （低字节在前），process_call 为 [写2, 读2]，block 为 count 之后的 N 字节。
    op 不携带 PEC 能力差异——本词表内全部操作都可带 PEC（Quick 除外，不支持）。
    """
    aw = (addr << 1) & 0xFF
    ar = ((addr << 1) | 1) & 0xFF
    if op == "send_byte":
        return [aw, command & 0xFF]
    if op in ("write_byte", "write_word"):
        return [aw, command & 0xFF, *data]
    if op == "block_write":
        return [aw, command & 0xFF, len(data), *data]
    if op == "receive_byte":
        return [ar, *data]
    if op == "read_byte":
        return [aw, command & 0xFF, ar, *data]
    if op == "read_word":
        return [aw, command & 0xFF, ar, *data]
    if op == "block_read":
        return [aw, command & 0xFF, ar, len(data), *data]
    if op == "process_call":
        return [aw, command & 0xFF, *data[:2], ar, *data[2:]]
    raise ValueError(f"未知 SMBus 操作: {op!r}（支持: {ALL_OPS}）")
