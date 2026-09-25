"""LIN 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

单帧入口 ``encode_lin(pid, data, ...)``；多帧序列 ``encode_lin_frames``。
UART 8N1 位流展开（LSB 先行），仅记录变化沿 → ``DigitalWave.from_segments``。
扰动参数：``break_bits``（缩到 < 解码阈值即短 break 缺陷）、``parity_error``
（PID 奇偶位翻转 → parity 错误帧）、``checksum_error``（校验和字节取反 →
checksum 错误帧）、``sync_byte``（多帧入口，改 sync 字节得 sync 错误头）、
``jitter_ui / drift_ppm / invert``。
"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave
from .decode import checksum_of, pid_of


def _uart_bits(byte: int) -> list[int]:
    """8N1 帧 = 起始位(0) + 8 数据位（LSB 先行）+ 停止位(1)。"""
    return [0] + [(byte >> k) & 1 for k in range(8)] + [1]


def encode_lin(
    pid: int,
    data,
    *,
    checksum: str = "auto",
    baud: float = 19200.0,
    break_bits: int = 13,
    parity_error: bool = False,
    checksum_error: bool = False,
    idle_bits: float = 2.0,
    jitter_ui: float = 0.0,
    drift_ppm: float = 0.0,
    invert: bool = False,
    seed: int | None = None,
) -> DigitalWave:
    """单帧合成：(帧 ID, data) → LIN 数字波形（通道 LIN；隐性=1 空闲高）。

    pid 为 6 位帧 ID（0–63）；data 为 1–8 字节（bytes 或整数序列）。
    checksum 模式 classic/enhanced/auto 与解码端同名参数同义。
    """
    frames = [{
        "pid": pid, "data": data, "checksum": checksum, "break_bits": break_bits,
        "parity_error": parity_error, "checksum_error": checksum_error,
    }]
    return encode_lin_frames(frames, baud=baud, idle_bits=idle_bits,
                             jitter_ui=jitter_ui, drift_ppm=drift_ppm,
                             invert=invert, seed=seed)


def encode_lin_frames(
    frames,
    *,
    baud: float = 19200.0,
    idle_bits: float = 2.0,
    jitter_ui: float = 0.0,
    drift_ppm: float = 0.0,
    invert: bool = False,
    seed: int | None = None,
) -> DigitalWave:
    """帧序列 → LIN 数字波形。frames 每项：{pid, data} + 可选覆盖：

    "checksum"（classic/enhanced/auto）、"break_bits"（默认 13）、
    "parity_error" / "checksum_error"（缺陷注入）、"sync_byte"（默认 0x55）。
    帧间 = ``idle_bits`` 位隐性空闲（帧头 break 紧随其后）。
    """
    rng = np.random.default_rng(seed)
    bit_t = 1.0 / float(baud)
    scale = 1.0 + drift_ppm * 1e-6                 # 发端钟差（恒定收发时钟比）
    segs: list[tuple[float, int]] = []
    cur = 1                                        # 隐性空闲
    t = idle_bits * bit_t                          # 前导空闲（无沿）

    def emit(bits: list[int], bt: float) -> float:
        nonlocal cur, t
        for lv in bits:
            if lv != cur:
                segs.append((t, lv))
                cur = lv
            t += bt
        return t

    for fi_, f in enumerate(frames):
        fid = int(f["pid"]) & 0x3F
        data = bytes(f.get("data") or b"")
        if not 1 <= len(data) <= 8:
            raise ValueError(f"LIN data 须为 1–8 字节，得 {len(data)}（帧 {fi_}）")
        bt = bit_t * scale
        emit([0] * int(f.get("break_bits", 13)), bt)   # break：显性
        emit([1], bt)                                  # delimiter：≥1 位隐性
        pid_raw = pid_of(fid)
        if f.get("parity_error"):
            pid_raw ^= 0x40                            # 翻转 P0 → 解码端 parity 错误
        mode = f.get("checksum", "auto")
        enhanced = (mode == "enhanced") or (
            mode == "auto" and not (0x3C <= fid <= 0x3F))
        ck = checksum_of(pid_raw, data, enhanced=enhanced)  # 按**发送**PID 计算（缺陷隔离）
        if f.get("checksum_error"):
            ck ^= 0xFF                                 # 校验和取反 → 解码端 checksum 错误
        for byte in ([int(f.get("sync_byte", 0x55)), pid_raw, *data, ck]):
            emit(_uart_bits(byte & 0xFF), bt)
        t += idle_bits * bt                            # 帧间空闲（无沿）
    t += bit_t                                         # 尾部余量

    times = np.array([s[0] for s in segs], dtype=np.float64)
    levels = np.array([s[1] for s in segs], dtype=np.uint8)
    if jitter_ui > 0:
        times = times + rng.uniform(-0.25, 0.25, times.size) * jitter_ui * bit_t
        times = np.maximum.accumulate(times)           # 保持单调
        keep = np.concatenate(([True], np.diff(times) > 1e-15))
        times, levels = times[keep], levels[keep]
    if invert:
        levels = 1 - levels
        init = 0
    else:
        init = 1
    return DigitalWave.from_segments(["LIN"], init, list(zip(times, levels)), t_end=t)
