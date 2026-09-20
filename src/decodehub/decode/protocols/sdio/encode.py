"""SDIO 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

语义帧列表 → SDCLK+SDCMD 数字波形。发送方在时钟下降沿驱动 CMD、上升沿采样；
帧间 CMD 释放为高（NCR 空闲）。R2 的内部 CRC7 与命令/应答 CRC7 与解码器共用
同一实现（规范 §4.5 示例位串是独立测试锚，见 test_sd1——不依赖编码器自证）。
"""

from __future__ import annotations

from ....shared.waves import DigitalWave
from .decode import crc7


def _frame48(tx: int, index: int, arg: int, *, crc_error: bool = False,
             crc_field: int | None = None) -> int:
    """48 位命令/应答字：start=0, tx, index[45:40], arg[39:8], CRC7[7:1], end=1。

    位串直接按帧坐标搭建；CRC 保护域 = 帧位 [47:8]（40 位，与解码器
    ``crc7(word >> 8, 40)`` 同一取法）。
    """
    word = ((tx & 1) << 46) | ((index & 0x3F) << 40) | ((arg & 0xFFFFFFFF) << 8)
    c = crc7(word >> 8, 40) ^ (1 if crc_error else 0)
    if crc_field is not None:
        c = crc_field                      # R3/R4：[7:1] 为保留 111111
    return word | ((c & 0x7F) << 1) | 1


def encode_sdio(
    frames,
    *,
    freq: float = 25e6,
    ncr_clocks: int = 4,
    lead_clocks: int = 8,
    drift_ppm: float = 0.0,
) -> DigitalWave:
    """语义帧列表 → SDIO 命令线数字波形（通道 SDCLK, SDCMD）。

    frames 每项：
    - {"dir": "cmd", "index", "arg", "crc_error": 可选}——host 命令；
    - {"dir": "resp", "rtype": "r1"|"r5"|"r6"|"r7", "index", "arg"}——48 位应答，
      index 为回显的请求索引；rtype "r3"|"r4" 时线上索引恒 63、CRC 位保留；
    - {"dir": "resp", "rtype": "r2", "payload", "crc_error": 可选}——136 位 R2，
      payload 为 120 位 CID/CSD 内容（内部 CRC7 由本函数计算）；
    - {"idle": 时钟数}——帧间额外空闲。
    ncr_clocks 为帧间 CMD 释放高电平的时钟数（spec NCR=2..8）；
    drift_ppm 为 SDCLK 每半周期的相对时钟漂移（扰动参数）。
    """
    half = 0.5 / freq
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"CLK": 0, "CMD": 1}
    t = 0.0

    def set_(**kw) -> None:
        nonlocal t
        t += half * (1.0 + drift_ppm * 1e-6)
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(bit: int) -> None:
        """一个时钟周期：下降沿驱动 bit，半周期后上升沿（采样点）。"""
        set_(CMD=bit, CLK=0)
        set_(CLK=1)

    def send(word: int, nbits: int) -> None:
        for i in range(nbits - 1, -1, -1):     # MSB 先行
            clock((word >> i) & 1)

    for _ in range(lead_clocks):
        clock(1)

    for f in frames:
        if "idle" in f:
            for _ in range(int(f["idle"])):
                clock(1)
            continue
        for _ in range(ncr_clocks):            # 帧间释放：CMD 拉高 ≥NCR
            clock(1)
        bad = bool(f.get("crc_error", False))
        if f["dir"] == "cmd":
            send(_frame48(1, int(f["index"]), int(f["arg"]), crc_error=bad), 48)
        elif f["rtype"] == "r2":
            # 136 位 R2，帧坐标直接搭建：[133:128] 保留 111111，payload 在
            # [127:8]，内部 CRC7 在 [7:1]，[0] 为 end bit（寄存器保留位 1 替换）。
            payload = int(f["payload"]) & ((1 << 120) - 1)
            crc = crc7(payload, 120) ^ (1 if bad else 0)
            send((0x3F << 128) | (payload << 8) | ((crc & 0x7F) << 1) | 1, 136)
        else:
            crc_field = 0x7F if f["rtype"] in ("r3", "r4") else None
            index = 63 if f["rtype"] in ("r3", "r4") else int(f.get("index", 0))
            send(_frame48(0, index, int(f.get("arg", 0)),
                          crc_error=bad, crc_field=crc_field), 48)

    for _ in range(2):
        clock(1)
    segs = [(tt, (st["CLK"] << 0) | (st["CMD"] << 1)) for tt, st in snaps]
    return DigitalWave.from_segments(("SDCLK", "SDCMD"), 0b00, segs, t_end=t)
