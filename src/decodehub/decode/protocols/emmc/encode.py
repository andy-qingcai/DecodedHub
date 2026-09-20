"""eMMC 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

语义事务列表 → eMMC 数字波形（通道 CLK / CMD / DAT0..DAT<w-1>）。每时钟 =
下降沿驱动本拍电平 + 半周期后上升沿（真总线时序：下降沿驱动、上升沿采样）。
方向对编码器不可见——编码的是线上的 wire view；数据块的 LSB 先行跨线分发与
每线独立 CRC16 按规格推导。

事务 dict 字段：
- ``cmd``（索引）/ ``arg``（32 位参数）；``resp``："r1"|"r1b"|"r2"|"r3"|None
  （缺省 "r1"；None = 无响应）；``resp_word``：短响应 32 位内容；
  ``resp_payload``：R2 的 128 位 CID/CSD 寄存器值（线 CRC7 覆盖其 [127:1]）；
- ``data``：单块字节串 / ``data_blocks``：多块列表（方向由命令索引推导，与
  解码端 ``_data_phase_of`` 同表）；``wr_status``："ok"|"crc"|"wrerr"；
  ``busy_clocks``：r1b / 写块后的 DAT0 低电平时钟数；
- 扰动：``cmd_crc_error`` / ``resp_crc_error`` / ``data_crc_error``（翻转对应
  CRC 的 LSB/MSB 得错误样本）、``cmd_end_error``（end 位 0 → form 错误）。
"""

from __future__ import annotations

from ....shared.waves import DigitalWave
from .decode import (_DATA_READ, _DATA_WRITE, _CMD6_ACCESS_READ,
                     _CMD6_ACCESS_WRITE, crc7, crc16_step)

_R3_INDEX_FIELD = 0b111111      # R3（OCR）的索引位恒 1


def _tx_frame(head_tx: int, index: int, word: int, *, crc_error: bool = False,
              end_error: bool = False) -> list[int]:
    bits = [0, head_tx]
    bits += [(index >> k) & 1 for k in range(5, -1, -1)]
    bits += [(word >> k) & 1 for k in range(31, -1, -1)]
    crc = crc7(bits)
    if crc_error:
        crc ^= 1
    bits += [(crc >> k) & 1 for k in range(6, -1, -1)]
    bits.append(0 if end_error else 1)
    return bits


def _r2_bits(payload: int, *, crc_error: bool = False) -> list[int]:
    """136 位 R2 长响应：start + tx=0 + 寄存器位 [127:1] + CRC7 + end。"""
    bits = [0, 0] + [(payload >> k) & 1 for k in range(127, 0, -1)]
    crc = crc7(bits)
    if crc_error:
        crc ^= 1
    bits += [(crc >> k) & 1 for k in range(6, -1, -1)]
    bits.append(1)
    return bits


def _block_layout(data: bytes, width: int) -> tuple[list[list[int]], list[int]]:
    """块字节 → (每线数据位流, 每线 CRC16 位流 MSB 先行)。

    字节 n 第 k 位落在 DAT[k mod w]、第 (8n+k)//w 个数据时钟（LSB 先行）。
    """
    n_bits = len(data) * 8
    lines: list[list[int]] = [[] for _ in range(width)]
    for i in range(n_bits):
        lines[i % width].append((data[i >> 3] >> (i & 7)) & 1)
    crc_bits: list[list[int]] = []
    for seq in lines:
        crc = 0
        for bit in seq:
            crc = crc16_step(crc, bit)
        crc_bits.append([(crc >> k) & 1 for k in range(15, -1, -1)])
    return lines, crc_bits


def encode_emmc(
    transactions,
    *,
    freq: float = 1e6,
    width: int = 1,
    idle_clocks: int = 2,
    lead_clocks: int = 4,
    cmd_crc_error: bool = False,
    resp_crc_error: bool = False,
    data_crc_error: bool = False,
) -> DigitalWave:
    """事务列表 → eMMC 数字波形（通道 CLK, CMD, DAT0..DAT<w-1>）。"""
    if width < 1 or width > 8:
        raise ValueError(f"width 必须在 1..8：{width}")
    half = 0.5 / freq
    channels = ["CLK", "CMD"] + [f"DAT{k}" for k in range(width)]
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"CLK": 0, "CMD": 1, **{f"DAT{k}": 1 for k in range(width)}}
    t = 0.0

    def set_(dt: float, **kw) -> None:
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(driven: dict[str, int] | None = None) -> None:
        """一个时钟周期：下降沿驱动本拍电平，上升沿采样。

        driven 缺省 = 全线空闲高（CMD/DAT 释放，仅 CLK 翻转）。
        """
        snap = {"CLK": 0, "CMD": 1, **{f"DAT{k}": 1 for k in range(width)}}
        if driven:
            snap.update(driven)
        set_(half, **snap)
        set_(half, CLK=1)

    def idle(n: int) -> None:
        for _ in range(n):
            clock()

    def send_frame(bits: list[int], line: str) -> None:
        for b in bits:
            clock({line: b})

    def data_phase(blocks: list[bytes], write: bool,
                   wr_status: str, busy_clocks: int, crc_error: bool) -> None:
        for data in blocks:
            lines, crc_bits = _block_layout(data, width)
            clock(dict.fromkeys([f"DAT{k}" for k in range(width)], 0))   # start
            for j in range(len(data) * 8 // width):
                driven = {f"DAT{k}": lines[k][j] for k in range(width)}
                clock(driven)
            for c in range(16):
                driven = {f"DAT{k}": crc_bits[k][c] for k in range(width)}
                if crc_error and c == 0:
                    driven[f"DAT0"] = 1 - driven[f"DAT0"]
                clock(driven)
            clock(dict.fromkeys([f"DAT{k}" for k in range(width)], 1))   # end
            if write:
                token = {"ok": (0, 1, 0), "crc": (1, 0, 1), "wrerr": (1, 1, 0)}[
                    wr_status]
                for b in token:
                    clock({"DAT0": b})
            # 编程忙只在 accepted 后发生；token 报错后主机直接重传。
            # 忙结束（DAT0 释放为高）后主机才允许发下一块起始位
            if busy_clocks and (not write or wr_status == "ok"):
                for _ in range(busy_clocks):
                    clock({"DAT0": 0})
                idle(idle_clocks)

    idle(lead_clocks)

    for txn in transactions:
        index = int(txn["cmd"])
        arg = int(txn.get("arg", 0))
        send_frame(_tx_frame(1, index, arg, crc_error=txn.get("cmd_crc_error",
                                                             cmd_crc_error),
                             end_error=txn.get("cmd_end_error", False)), "CMD")
        idle(idle_clocks)
        resp = txn.get("resp", "r1")
        if resp == "r2":
            payload = int(txn.get("resp_payload", 0))
            send_frame(_r2_bits(payload, crc_error=txn.get("resp_crc_error",
                                                           resp_crc_error)), "CMD")
        elif resp is not None:
            r_index = _R3_INDEX_FIELD if resp == "r3" else index
            send_frame(_tx_frame(0, r_index, int(txn.get("resp_word", 0)),
                                 crc_error=txn.get("resp_crc_error",
                                                   resp_crc_error)), "CMD")
        idle(idle_clocks)
        busy = int(txn.get("busy_clocks", 0))
        if resp == "r1b" and busy:
            for _ in range(busy):
                clock({"DAT0": 0})
            idle(idle_clocks)

        blocks = (txn["data_blocks"] if "data_blocks" in txn
                  else [txn["data"]] if "data" in txn else [])
        if blocks:
            direction = _data_direction(index, arg)
            data_phase(list(blocks), direction == "w",
                       txn.get("wr_status", "ok"), int(txn.get("data_busy", 0)),
                       txn.get("data_crc_error", data_crc_error))
        idle(idle_clocks)

    segs = [(tt, _snapshot_bits(channels, st)) for tt, st in snaps]
    return DigitalWave.from_segments(channels, _snapshot_bits(channels, {}),
                                     segs, t_end=t)


def _data_direction(index: int, arg: int) -> str:
    """命令 → 数据相方向（与解码端 _data_phase_of 同表）。"""
    if index in _DATA_READ:
        return "r"
    if index in _DATA_WRITE:
        return "w"
    if index == 6:
        access = (arg >> 24) & 0x3F
        if access == _CMD6_ACCESS_READ:
            return "r"
        if access == _CMD6_ACCESS_WRITE:
            return "w"
    return ""


def _snapshot_bits(channels: list[str], snap: dict[str, int]) -> int:
    bits = 0
    for k, name in enumerate(channels):
        bits |= (snap.get(name, 1) & 1) << k
    return bits
