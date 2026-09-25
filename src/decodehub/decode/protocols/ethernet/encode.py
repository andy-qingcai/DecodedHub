"""Ethernet 10BASE-T 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import struct
import zlib

import numpy as np

from ....shared.waves import DigitalWave


_PREAMBLE_BYTE = 0x55     # 线上 LSB 先行 → 1010… 交替
_SFD = 0xD5               # 线上 1010_1011：末两位打破交替，即帧起点标志
_MIN_FRAME_NO_FCS = 60    # 最小帧 64 字节含 FCS → FCS 前 60 字节
_TRUNC_BYTES = 32         # runt_at 截断保留的字节数（< 64 即 runt）


def _mac_bytes(v) -> bytes:
    """int（48 位整数）或 6 字节序列 → 6 字节大端。"""
    if isinstance(v, (bytes, bytearray, list, tuple)):
        b = bytes(v)
        if len(b) != 6:
            raise ValueError(f"MAC 须为 6 字节，得 {len(b)}")
        return b
    iv = int(v)
    if not 0 <= iv < (1 << 48):
        raise ValueError(f"MAC 整数超 48 位: {v!r}")
    return iv.to_bytes(6, "big")


def _frame_bytes(dst, src, t_or_l: int, payload) -> bytes:
    """(dst, src, Type-or-Length, payload) → FCS 前的字节串（含必要填充）。"""
    t_or_l = int(t_or_l)
    if not 0 <= t_or_l <= 0xFFFF:
        raise ValueError(f"Type-or-Length 超出 16 位: {t_or_l}")
    data = bytes(payload)
    if t_or_l < 0x0600 and t_or_l != len(data):
        raise ValueError(f"长度域帧的 length={t_or_l} 与 payload 长度 {len(data)} 不一致")
    frame = _mac_bytes(dst) + _mac_bytes(src) + struct.pack(">H", t_or_l) + data
    if len(frame) < _MIN_FRAME_NO_FCS:      # 发送方填充至最小帧（不含 FCS）
        frame += b"\x00" * (_MIN_FRAME_NO_FCS - len(frame))
    return frame


def _halves(bit: int) -> tuple[int, int]:
    """Manchester 半位电平：IEEE 802.3 惯例，1 = 位中 低→高，0 = 高→低。

    位 1 → (0, 1)；位 0 → (1, 0)。返回 (前半, 后半) 的极性线电平。
    """
    return (0, 1) if bit else (1, 0)


def encode_ethernet(
    frames,
    *,
    speed: str = "10m",
    ifg_bits: int = 96,
    preamble_bits: int = 56,
    jitter_ui: float = 0.0,
    drift_ppm: float = 0.0,
    fcs_error_at=None,
    runt_at=None,
    extra_bits_at=None,
    seed: int | None = None,
) -> DigitalWave:
    """语义帧列表 → 10BASE-T 差分对（TD+/TD−）数字波形。

    frames 每项：``(dst_mac, src_mac, ethertype_or_len, payload_bytes)``；
    MAC 用 48 位 int 或 6 字节序列。ethertype_or_len ≥ 0x0600 按 EtherType
    处理（payload 自动补零至最小帧）；≤ 1500 按长度域处理（须与 payload
    长度一致，填充照补、解码端按 length 剔除）。

    扰动参数（错误注入）：
    - ``ifg_bits``：帧间空闲位数；线路须可分辨地回空闲，<2 按 2 位实现；
    - ``preamble_bits``：前导码位数（8 的倍数，缺省 56）；SFD 0xD5 恒附加，
      减小它即可制造「前导码缺损」同步恢复样本；
    - ``jitter_ui``：每条沿 ±0.25×UI 均匀抖动（maximum.accumulate 保单调）；
    - ``drift_ppm``：发端位时间整体缩放（恒定钟差，解码端时钟恢复吸收）；
    - ``fcs_error_at``：第 N 帧（0 起）FCS 翻转一位 → 解码端 ``fcs``；
    - ``runt_at``：第 N 帧截断到 32 字节 → ``runt``（解码端免校验 FCS）；
    - ``extra_bits_at``：第 N 帧尾部附加 1 个 Manchester 位 → ``alignment``。

    speed 仅支持 "10m"（10 Mbit/s）；其余值为配置错误（ValueError）。
    """
    if speed != "10m":
        raise ValueError(f"仅支持 10BASE-T（speed='10m'），得到 {speed!r}；"
                         "100BASE-TX 等 unsupported")
    if preamble_bits < 0 or preamble_bits % 8:
        raise ValueError(f"preamble_bits 须为 8 的非负倍数，得 {preamble_bits}")

    rng = np.random.default_rng(seed)
    scale = 1.0 + drift_ppm * 1e-6
    t2 = 0.5e-7 * scale                      # 半位 50 ns
    idle_halves = max(2, int(ifg_bits)) * 2  # 帧间空闲（半位计）
    fcs_err = set() if fcs_error_at is None else {int(fcs_error_at)}
    runts = set() if runt_at is None else {int(runt_at)}
    extra = set() if extra_bits_at is None else {int(extra_bits_at)}

    segs: list[tuple[float, int]] = []
    t = 8.0 * 2 * t2                         # 前导空闲（电平不变，无沿）
    cur = 0                                  # (TD+ | TD−<<1)：空闲双 0
    for fi, f in enumerate(frames):
        dst, src, t_or_l, payload = f
        body = _frame_bytes(dst, src, t_or_l, payload)
        if fi in runts:
            body = body[:_TRUNC_BYTES]
        fcs = zlib.crc32(body) & 0xFFFFFFFF
        if fi in fcs_err:
            fcs ^= 1
        out = body + struct.pack("<I", fcs)  # FCS 线上低字节在前（反射 CRC）

        bits: list[int] = [b for _ in range(preamble_bits // 8)
                           for b in _lsb_bits(_PREAMBLE_BYTE)]
        bits += _lsb_bits(_SFD)
        for byte in out:
            bits += _lsb_bits(byte)
        if fi in extra:
            bits += [0]                     # 尾部多 1 位 → 解码端对齐错

        for bit in bits:
            h0, h1 = _halves(bit)
            for h in (h0, h1):
                snap = h | ((1 - h) << 1)   # TD− 恒为 TD+ 反相（差分驱动）
                if snap != cur:
                    segs.append((t, snap))
                    cur = snap
                t += t2
        if cur != 0:                        # 回空闲：包络下降沿（帧界恢复点）
            segs.append((t, 0))
            cur = 0
        t += idle_halves * t2               # 帧间空闲（双 0，无沿）

    times = np.array([s0 for s0, _ in segs], dtype=np.float64)
    levels = np.array([lv for _, lv in segs], dtype=np.uint8)
    if jitter_ui > 0 and times.size:
        times = times + rng.uniform(-0.25, 0.25, times.size) * jitter_ui * 2 * t2
        times = np.maximum.accumulate(times)          # 保持单调
        keep = np.concatenate(([True], np.diff(times) > 1e-15))
        times, levels = times[keep], levels[keep]
    return DigitalWave.from_segments(["TD+", "TD-"], 0, list(zip(times, levels)), t_end=t)


def _lsb_bits(byte: int) -> list[int]:
    """字节 → 线上位序列（LSB 先行，Ethernet 惯例）。"""
    return [(byte >> k) & 1 for k in range(8)]
