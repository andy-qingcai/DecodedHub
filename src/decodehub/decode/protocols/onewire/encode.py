"""1-Wire 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave
from .decode import crc8_dallas

# 标准速率时序（秒）；Overdrive 全部 ÷10（spec: AN126 / DS18B20 手册）
_STD = {
    "rst_low": 480e-6,     # 复位低电平（spec ≥480µs）
    "pres_delay": 30e-6,   # 释放 → presence 下降沿（spec 窗口 15–60µs）
    "pres_width": 120e-6,  # presence 低脉冲宽度（spec 60–240µs）
    "rst_total": 480e-6,   # 释放后到首时隙的高电平保持（含 presence 窗口）
    "slot": 60e-6,         # 时隙长度
    "w0_low": 60e-6,       # 写 0：拉低整个时隙
    "w1_low": 6e-6,        # 写 1：拉低 1–15µs（取 6µs 典型值）
    "r_low": 2e-6,         # 读时隙主机起始低电平（spec ≥1µs）
    "r0_hold": 25e-6,      # 读 0：从机拉低保持点（须覆盖 15µs 采样点）
    "recover": 1e-6,       # 时隙间恢复（spec ≥1µs）
}


def _byte_bits(value: int) -> list[int]:
    """字节 → 线序位流（LSB 先行）。"""
    return [(int(value) >> k) & 1 for k in range(8)]


def _rom_bytes(family: int, serial: int, crc_error: bool) -> list[int]:
    """(family, serial) → 8 字节 ROM（family 1B + 序列 6B 小端 + CRC-8 LSB）。

    crc_error 翻转 CRC 字节的最低位（线上最低位先传），制造 crc 错误样本。
    """
    serial = int(serial) & ((1 << 48) - 1)
    head = [int(family) & 0xFF] + [(serial >> (8 * k)) & 0xFF for k in range(6)]
    bits = [b for v in head for b in _byte_bits(v)]   # 线序 = family+序列
    crc = crc8_dallas(bits)
    if crc_error:
        crc ^= 0x01
    return head + [crc]


def encode_onewire(
    payload,
    *,
    overdrive: bool = False,
    reset: bool = True,
    presence: bool = True,
    jitter_ui: float = 0.0,
    drift_ppm: float = 0.0,
    seed: int | None = None,
) -> DigitalWave:
    """语义序列 → 1-Wire 单通道（DQ）数字波形（空闲高，仅记变化沿）。

    payload 每项：
    - int                              主机写字节（8 个写时隙，LSB 先行）；
    - {"read": int}                    读时隙字节（主机起始 + 从机响应位流）；
    - {"rom": (family, serial)}        Match ROM 载荷：写 8 字节（自动补 CRC-8）；
    - {"rom_read": (family, serial)}   Read ROM 载荷：读 8 字节（自动补 CRC-8）；
    - {"search": (family, serial)}     Search ROM 三元组流（64×(位, 补, 选择)）；
      以上 rom/search 项可加 "crc_error": True 翻转 ROM CRC 位（错误样本）。

    reset=True 前置复位低脉冲；presence=False 抑制从机 presence（制造
    no_presence 样本）；jitter_ui ±0.25×时隙 抖动（≤0.1 安全，写 1 低脉冲
    仅 0.1 时隙、读 0 保持点 0.42 时隙）；drift_ppm 全局时序缩放（时序漂移）。
    其余字段形不接受 → ValueError（配置错误 fail fast）。
    """
    k = (0.1 if overdrive else 1.0) * (1.0 + drift_ppm * 1e-6)
    T = {name: v * k for name, v in _STD.items()}

    segs: list[tuple[float, int]] = []
    state = {"lv": 1}
    t = 0.0

    def edge(lv: int) -> None:
        if lv != state["lv"]:
            segs.append((t, lv))
            state["lv"] = lv

    def advance(dt: float) -> None:
        nonlocal t
        t += dt

    def write_slot(bit: int) -> None:
        low = T["w1_low"] if bit else T["w0_low"]
        edge(0)
        advance(low)
        edge(1)
        advance(T["slot"] - low + T["recover"])

    def read_slot(bit: int) -> None:
        edge(0)
        advance(T["r_low"])
        if bit == 0:
            # 主机起始 + 从机保持合并为一段低（覆盖 15µs 采样点），至 r0_hold 释放
            advance(T["r0_hold"] - T["r_low"])
            edge(1)
            advance(T["slot"] - T["r0_hold"] + T["recover"])
        else:
            edge(1)                    # 主机释放，上拉保持高到时隙结束
            advance(T["slot"] - T["r_low"] + T["recover"])

    def reset_seq() -> None:
        edge(0)
        advance(T["rst_low"])
        edge(1)
        if presence:
            advance(T["pres_delay"])
            edge(0)
            advance(T["pres_width"])
            edge(1)
        advance(T["rst_total"])

    advance(T["slot"])                 # 前导空闲（首沿不在 t=0，利于采样量化）
    if reset:
        reset_seq()
    for item in payload:
        if isinstance(item, int):
            for b in _byte_bits(item):
                write_slot(b)
        elif isinstance(item, dict) and "read" in item:
            for b in _byte_bits(item["read"]):
                read_slot(b)
        elif (isinstance(item, dict)
              and any(key in item for key in ("rom", "rom_read", "search"))):
            key = next(k_ for k_ in ("rom", "rom_read", "search") if k_ in item)
            fam, ser = item[key]
            rom8 = _rom_bytes(fam, ser, bool(item.get("crc_error")))
            if key == "rom":
                for v in rom8:
                    for b in _byte_bits(v):
                        write_slot(b)
            elif key == "rom_read":
                for v in rom8:
                    for b in _byte_bits(v):
                        read_slot(b)
            else:                      # search：64×(位, 补, 选择) 三元组流
                for v in rom8:
                    for b in _byte_bits(v):
                        write_slot(b)
                        write_slot(1 - b)
                        write_slot(b)
        else:
            raise ValueError(f"不支持的 payload 项: {item!r}")
    advance(T["slot"])                 # 尾部余量

    times = np.array([s[0] for s in segs], dtype=np.float64)
    levels = np.array([s[1] for s in segs], dtype=np.uint8)
    if jitter_ui > 0 and times.size:
        rng = np.random.default_rng(seed)
        times = times + rng.uniform(-0.25, 0.25, times.size) * jitter_ui * T["slot"]
        times = np.maximum.accumulate(times)   # 保持单调
        # 相邻沿最小间隔（写 0 释放沿与下一写 1 拉低沿仅隔 1µs 恢复，抖动
        # 大于该值时保持**沿序**——迟到的沿顺延 1ps，而不是与前一沿合并换序）
        times[1:] = np.maximum(times[1:], times[:-1] + 1e-12)
        keep = np.concatenate(([True], np.diff(times) > 1e-15))
        times, levels = times[keep], levels[keep]
    return DigitalWave.from_segments(["DQ"], 1, list(zip(times, levels)), t_end=t)
