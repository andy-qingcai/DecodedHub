"""合成与导出助手（兼容门面，ADR-012/026）。

各协议的合成编码器在 decodehub.decode.protocols/<协议>/encode.py；本模块保留
通用助手（analogify / save_kingst_csv），历史符号 ``encode_<protocol>`` 经
模块 __getattr__ 惰性转发到协议目录——新协议无需在此登记。
"""

from __future__ import annotations

import importlib

import numpy as np

from ..shared.waves import AnalogChannel, DigitalWave


def __getattr__(name: str):
    if name.startswith("encode_"):
        from .plugins import load_plugins

        proto = name[len("encode_"):]
        for desc in load_plugins():
            if desc.protocol == proto:
                mod = importlib.import_module(f"{desc.module}.encode")
                return getattr(mod, name)
    raise AttributeError(
        f"{__name__!r} 无属性 {name!r}（协议编码器在 protocols/<p>/encode.py）"
    )


# -------------------------------------------------------------- 模拟化 ---

def analogify(
    wave: DigitalWave,
    name: str,
    fs: float,
    v_low: float = 0.0,
    v_high: float = 3.3,
    rise_s: float | None = None,
    noise_sigma: float = 0.0,
    seed: int | None = None,
) -> AnalogChannel:
    """数字波形 → 模拟通道（带摆率与噪声），供 slicer 路径测试。"""
    rng = np.random.default_rng(seed)
    n = max(2, int(np.ceil((wave.t_end - wave.t_start) * fs)) + 1)
    t = wave.t_start + np.arange(n) / fs
    logical = np.zeros(n, dtype=np.float64)
    for i, ti in enumerate(t):
        logical[i] = wave.level_at(name, float(ti))
    v = v_low + (v_high - v_low) * logical
    if rise_s and rise_s > 0:
        r = max(1, int(rise_s * fs))
        kernel = np.ones(r) / r
        v = np.convolve(v, kernel, mode="same")
    if noise_sigma > 0:
        v = v + rng.normal(0, noise_sigma, n)
    return AnalogChannel(name=name, samples=v.astype(np.float32), units="V",
                         t0=wave.t_start, dt=1.0 / fs)


def save_kingst_csv(wave: DigitalWave, path, channels: list[str] | None = None) -> None:
    """把 DigitalWave 存为 Kingst CSV 格式（examples / MCP 冒烟测试造数据用）。"""
    chs = channels or list(wave.channels)
    bits = [wave.channels.index(c) for c in chs]
    with open(path, "w", encoding="utf-8") as f:
        f.write("Time[s], " + ", ".join(chs) + "\n")
        f.write(f"{wave.t_start:.9f}, " + ", ".join(str((wave.initial >> b) & 1) for b in bits) + "\n")
        for t, snap in zip(wave.edges_t, wave.edges_levels):
            f.write(f"{t:.9f}, " + ", ".join(str((int(snap) >> b) & 1) for b in bits) + "\n")
