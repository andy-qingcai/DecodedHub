"""SENT 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave
from .decode import NIBBLE_BASE, PAUSE_TICKS, SYNC_TICKS, crc4_sent

CHANNEL = "SENT"
PAUSE_PULSE_TICKS = 320   # 编码端 pause pulse 周期（规格只设 ≥300 下限）


def _nibble_intervals(status: int, data24: int, crc_rx: int) -> list[int]:
    """帧 = sync + status + 6 data + CRC 的 tick 间隔序列（不含 pause）。"""
    data_nibs = [(data24 >> (4 * (5 - k))) & 0xF for k in range(6)]
    return ([SYNC_TICKS]
            + [NIBBLE_BASE + status]
            + [NIBBLE_BASE + n for n in data_nibs]
            + [NIBBLE_BASE + crc_rx])


def encode_sent(
    status: int,
    data24: int,
    *,
    tick_s: float = 3e-6,
    pause: bool = False,
    jitter_ticks: float = 0.0,
    drift_ppm: float = 0.0,
    crc_error: bool = False,
    interval_error: bool = False,
    idle_ticks: float = 8.0,
    seed: int | None = None,
) -> DigitalWave:
    """单帧（status + 24 bit 数据）→ SENT 数字波形（通道 SENT，空闲高）。

    扰动注入：``crc_error`` 翻转 CRC nibble 最低位（解码端 crc 错误字段）；
    ``interval_error`` 把第 3 个数据 nibble 的间隔改为 30 tick（12–27 档外、
    又非 sync/pause → invalid_nibble）；``jitter_ticks`` 每条沿 ±jitter 均匀
    抖动（tick 单位）；``drift_ppm`` 发端 tick 周期钟差。
    """
    return encode_sent_frames(
        [(status, data24)], tick_s=tick_s, pause=pause,
        jitter_ticks=jitter_ticks, drift_ppm=drift_ppm,
        crc_error=crc_error, interval_error=interval_error,
        idle_ticks=idle_ticks, seed=seed)


def encode_sent_frames(
    frames,
    *,
    tick_s: float = 3e-6,
    pause: bool = False,
    jitter_ticks: float = 0.0,
    drift_ppm: float = 0.0,
    crc_error: bool = False,
    interval_error: bool = False,
    idle_ticks: float = 8.0,
    seed: int | None = None,
) -> DigitalWave:
    """语义帧列表 → SENT 数字波形。

    frames 每项：(status, data24) 二元组，或 dict（键 ``status``/``data`` 必填，
    可选 ``pause``/``crc_error``/``interval_error`` 覆盖全局值）。帧展开为 tick
    边界序列，每边界 1 tick 低脉冲、只记变化沿（uart 先例）；
    ``drift_ppm`` 按帧序号累积缩放 tick 周期（发端钟差）。
    """
    if tick_s <= 0:
        raise ValueError(f"tick_s 必须为正，得到 {tick_s}")
    rng = np.random.default_rng(seed)
    t = idle_ticks * tick_s          # 前导空闲（无沿）
    segs: list[tuple[float, int]] = []
    level = 1                        # 空闲高
    for fi, item in enumerate(frames):
        if isinstance(item, dict):
            status = int(item["status"])
            data24 = int(item["data"])
            f_pause = bool(item.get("pause", pause))
            f_crc_err = bool(item.get("crc_error", crc_error))
            f_ival_err = bool(item.get("interval_error", interval_error))
        else:
            status, data24 = int(item[0]), int(item[1])
            f_pause, f_crc_err, f_ival_err = pause, crc_error, interval_error
        if not 0 <= status <= 15:
            raise ValueError(f"status 须为 0–15，得到 {status}")
        if not 0 <= data24 <= 0xFFFFFF:
            raise ValueError(f"data24 须为 24 bit，得到 {data24:#x}")
        data_nibs = [(data24 >> (4 * (5 - k))) & 0xF for k in range(6)]
        crc_rx = crc4_sent(status, data_nibs)
        if f_crc_err:
            crc_rx ^= 0x1

        intervals = _nibble_intervals(status, data24, crc_rx)
        if f_pause:
            intervals.append(PAUSE_PULSE_TICKS)
        if f_ival_err:
            # 第 3 个数据 nibble 的间隔改为 30 tick：超出 12–27 档且非 sync/pause
            intervals[4] = 30

        bt = tick_s * (1.0 + drift_ppm * 1e-6 * fi)   # 帧级钟差（uart 先例）
        for width in intervals:
            fall = t
            rise = fall + bt                          # 低脉冲 ≈1 tick
            segs.append((fall, 0))
            segs.append((rise, 1))
            t = fall + width * bt                     # 下一边界 = 本间隔终点
                                                 # （背靠背：下一帧 sync 紧随）
    # 收尾沿（仅末帧）：闭合末帧 CRC（或 pause）间隔——模拟采集在其后不久结束
    segs.append((t, 0))
    segs.append((t + bt, 1))
    t = t + bt

    falls = np.array([s[0] for s in segs[::2]], dtype=np.float64)
    rises = np.array([s[0] for s in segs[1::2]], dtype=np.float64)
    if jitter_ticks > 0:
        jt = jitter_ticks * tick_s
        if falls.size:
            falls = falls + rng.uniform(-jt, jt, falls.size)
            falls = np.maximum.accumulate(falls)      # 保持单调
        if rises.size:
            rises = rises + rng.uniform(-jt, jt, rises.size)
        rises = np.maximum(rises, falls + 0.05 * tick_s)  # 低脉冲不塌缩
    edges: list[tuple[float, int]] = []
    for fa, ri in zip(falls, rises):
        edges.append((float(fa), 0))
        edges.append((float(ri), 1))
    t_end = float(rises[-1] + 2 * tick_s) if rises.size else t
    return DigitalWave.from_segments([CHANNEL], 1, edges, t_end=t_end)
