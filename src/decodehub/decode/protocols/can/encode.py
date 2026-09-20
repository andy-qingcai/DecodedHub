"""CAN 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

from ....shared.waves import DigitalWave
from .decode import crc15


def _msb_bits(value: int, width: int) -> list[int]:
    return [(value >> k) & 1 for k in range(width - 1, -1, -1)]


def _stuff_positions(bits: list[int]) -> tuple[list[int], list[int]]:
    """5 连同取反填充（ISO：域含 CRC 序列末位，末游程为 5 时定界符前也要插）；
    返回 (填充后位流, 填充位下标列表)。"""
    out: list[int] = []
    pos: list[int] = []
    run_bit, run_len = -1, 0
    for b in bits:
        if run_len == 5:
            pos.append(len(out))
            sb = 1 - run_bit
            out.append(sb)
            run_bit, run_len = sb, 1
        out.append(b)
        if b == run_bit:
            run_len += 1
        else:
            run_bit, run_len = b, 1
    if run_len == 5:              # CRC 序列末 5 连同 → 定界符前填充位
        pos.append(len(out))
        out.append(1 - run_bit)
    return out, pos


def _frame_bits(f: dict) -> list[int]:
    """单帧完整位流 = 填充域（SOF..CRC）+ 原始尾部（定界/ACK/EOF）。"""
    ext = bool(f.get("ext"))
    remote = bool(f.get("remote"))
    ident = int(f["id"])
    dlc = int(f.get("dlc", len(f.get("data") or [])))
    data = list(f.get("data") or [])
    raw = [0]                                     # SOF
    if not ext:
        raw += _msb_bits(ident, 11)               # ID10..ID0
        raw += [1 if remote else 0, 0]            # RTR, IDE
        raw += [1 if f.get("fdf") else 0]         # r0（隐性 = FDF → CAN FD）
        data_start = 19
    else:
        raw += _msb_bits(ident >> 18, 11)         # 基本 ID（ID28..ID18）
        raw += [1, 1]                             # SRR, IDE（均隐性）
        raw += _msb_bits(ident & 0x3FFFF, 18)     # 扩展 ID（ID17..ID0）
        raw += [1 if remote else 0, 0, 1 if f.get("fdf") else 0]  # rtr, r1, r0
        data_start = 39
    raw += _msb_bits(dlc, 4)
    if not remote:
        for byte in data:
            raw += _msb_bits(byte & 0xFF, 8)
    crc = crc15(raw[:data_start + (0 if remote else 8 * dlc)])
    if f.get("crc_error"):
        crc ^= 1
    raw += _msb_bits(crc, 15)
    stuffed, pos = _stuff_positions(raw)
    # 注：stuff_error 依赖 pos 非空（首个填充位存在）；测试用例须构造含 5 连同
    # 游程的载荷（如 0x2A3 + 全 0 数据），否则注入静默 no-op
    if f.get("stuff_error") and pos:
        del stuffed[pos[0]]                       # 撤掉首个填充位 → 6 连同
    tail = [1, 0 if f.get("acked", True) else 1, 1] + [1] * 7  # 定界/ACK/定界/EOF
    return stuffed + tail


def encode_can(
    frames,
    *,
    baud: float = 500000.0,
    idle_bits: int = 2,
    drift_ppm: float = 0.0,
) -> DigitalWave:
    """语义帧列表 → CAN 单线位流波形（通道 CAN；隐性=1 空闲高，显性=0）。

    frames 每项：{id, ext=False, remote=False, dlc, data=[字节]}；可选
    "acked"=True / "crc_error" / "stuff_error"（撤掉首个填充位）/ "fdf"
    （r0 隐性 → CAN FD 帧，解码端告警跳过）。帧间 = 3 位帧间隔 + idle_bits。
    drift_ppm 按帧整体缩放位时间（发端钟差；解码端硬同步应吸收）。
    """
    bt0 = 1.0 / float(baud)
    scale = 1.0 + drift_ppm * 1e-6
    segs: list[tuple[float, int]] = []
    cur = 1                                       # 隐性空闲
    t = 0.0

    def emit(bit: int, bt: float) -> None:
        nonlocal t, cur
        t += bt
        if bit != cur:
            cur = bit
            segs.append((t, cur))

    t += 8 * bt0                                  # 前导空闲（无沿）
    for f in frames:
        bt = bt0 * scale
        for bit in _frame_bits(f):
            emit(bit, bt)
        for _ in range(3 + int(idle_bits)):       # 帧间隔
            emit(1, bt)
    return DigitalWave.from_segments(("CAN",), 1, segs, t_end=t)
