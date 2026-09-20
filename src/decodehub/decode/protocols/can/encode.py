"""CAN 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

from ....shared.waves import DigitalWave
from .decode import crc15, crc17, crc21

_FD_LEN = {9: 12, 10: 16, 11: 20, 12: 24, 13: 32, 14: 48, 15: 64}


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


def _frame_bits(f: dict) -> list[tuple[int, str]]:
    """单帧完整位流 = [(位, 相位)]；相位 "a"=仲裁速率 / "d"=FD 数据速率。

    经典帧 = 填充域（SOF..CRC）+ 原始尾部（定界/ACK/EOF）；FD 帧（fdf=True）
    走 _fd_frame。
    """
    if f.get("fdf"):
        return _fd_frame(f)
    ext = bool(f.get("ext"))
    remote = bool(f.get("remote"))
    ident = int(f["id"])
    dlc = int(f.get("dlc", len(f.get("data") or [])))
    data = list(f.get("data") or [])
    raw = [0]                                     # SOF
    if not ext:
        raw += _msb_bits(ident, 11)               # ID10..ID0
        raw += [1 if remote else 0, 0]            # RTR, IDE
        raw += [0]                                # r0（经典恒显性）
        data_start = 19
    else:
        raw += _msb_bits(ident >> 18, 11)         # 基本 ID（ID28..ID18）
        raw += [1, 1]                             # SRR, IDE（均隐性）
        raw += _msb_bits(ident & 0x3FFFF, 18)     # 扩展 ID（ID17..ID0）
        raw += [1 if remote else 0, 0, 0]         # rtr, r1, r0（均按经典语义）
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
    return [(b, "a") for b in stuffed + tail]


def _fd_frame(f: dict) -> list[tuple[int, str]]:
    """CAN FD 帧（ISO 11898-1:2015）。

    布局：SOF + ID + RRS(0) + [SRR/IDE/ID18] + FDF(1) + res(0) + BRS + ESI
    + DLC + 数据 + SBC（3 位格雷码 mod 8 + 偶校验）+ CRC-17/21 + 固定填充
    + 定界 + ACK + EOF。CRC 覆盖**含动态填充位**的线码流（SOF..数据末位）；
    固定填充 = SBC+CRC 域每 4 位后 + 末位后各一颗取反前位的填充位。速率：
    SOF..BRS 仲裁速率，ESI..CRC 定界符数据速率，ACK 起仲裁速率。
    """
    if f.get("remote"):
        raise ValueError("CAN FD 无远程帧")
    ext = bool(f.get("ext"))
    ident = int(f["id"])
    dlc = int(f.get("dlc", len(f.get("data") or [])))
    data = list(f.get("data") or [])
    plen = _FD_LEN.get(dlc, dlc)
    if len(data) != plen:
        raise ValueError(f"FD 载荷须为 {plen} 字节（DLC={dlc}），得 {len(data)}")
    brs = 1 if f.get("brs") else 0
    esi = 1 if f.get("esi") else 0
    head = [0]                                    # SOF
    if not ext:
        head += _msb_bits(ident, 11) + [0, 0]     # ID10..ID0, RRS, IDE
        head += [1, 0, brs, esi]                  # FDF, res, BRS, ESI
        brs_raw = 16
    else:
        head += _msb_bits(ident >> 18, 11) + [1, 1]          # 基本 ID, SRR, IDE
        head += _msb_bits(ident & 0x3FFFF, 18)
        head += [0, 1, 0, brs, esi]               # RRS, FDF, res, BRS, ESI
        brs_raw = 35
    head += _msb_bits(dlc, 4)
    for byte in data:
        head += _msb_bits(byte & 0xFF, 8)
    stuffed, pos = _stuff_positions(head)         # 动态填充域止于数据末位
    if f.get("stuff_error") and pos:
        del stuffed[pos[0]]                       # 撤掉首个填充位 → 6 连同
    stuff_count = len(stuffed) - len(head)
    crc = (crc17 if plen <= 16 else crc21)(stuffed)
    if f.get("crc_error"):
        crc ^= 1
    c = stuff_count % 8
    b2, b1, b0 = (c >> 2) & 1, (c >> 1) & 1, c & 1
    field = [b2, b2 ^ b1, b1 ^ b0, b0] + _msb_bits(crc, 17 if plen <= 16 else 21)
    if f.get("sbc_error"):
        field[1] ^= 1                             # 翻转格雷码位 → 解码端 sbc 错误
    fixed: list[int] = []                         # 固定填充（CRC17 共 6 颗）
    for i, b in enumerate(field, 1):
        fixed.append(b)
        if i % 4 == 0 or i == len(field):
            fixed.append(1 - b)
    # 速率标注：仅在 BRS=1 时切换——填充位在 raw 位 ri 之前（时序在 ri-1 位元
    # 后）→ 数据相 iff ri > BRS 位；BRS=0 帧全程仲裁速率
    out: list[tuple[int, str]] = []
    ri = 0
    pos_set = set(pos)
    for si, b in enumerate(stuffed):
        out.append((b, "d" if brs and ri > brs_raw else "a"))
        if si not in pos_set:
            ri += 1
    ph = "d" if brs else "a"
    out += [(b, ph) for b in fixed]               # SBC+CRC+固定填充
    out += [(1, ph),                              # CRC 定界符（数据相最后一位）
            (0 if f.get("acked", True) else 1, "a"), (1, "a")]
    out += [(1, "a")] * 7                         # EOF
    return out


def encode_can(
    frames,
    *,
    baud: float = 500000.0,
    data_baud: float = 2000000.0,
    idle_bits: int = 2,
    drift_ppm: float = 0.0,
) -> DigitalWave:
    """语义帧列表 → CAN 单线位流波形（通道 CAN；隐性=1 空闲高，显性=0）。

    frames 每项：{id, ext=False, remote=False, dlc, data=[字节]}；可选
    "acked"=True / "crc_error" / "stuff_error"（撤掉首个填充位，经典与 FD
    帧皆可）；FD 帧："fdf"=True（+ 可选 "brs"/"esi"/"sbc_error"，FD 无远程
    帧，载荷长度须与 DLC 映射一致）。帧间 = 3 位帧间隔 + idle_bits。
    drift_ppm 按帧整体缩放位时间（发端钟差；解码端硬同步应吸收）。
    """
    bt0 = 1.0 / float(baud)
    btd0 = 1.0 / float(data_baud)
    scale = 1.0 + drift_ppm * 1e-6
    segs: list[tuple[float, int]] = []
    cur = 1                                       # 隐性空闲
    t = 0.0

    def emit(bit: int, bt: float) -> None:
        # 沿记在位元起点：电平属于它自己的位元（速率切换处位元宽度才不会错位）
        nonlocal t, cur
        if bit != cur:
            cur = bit
            segs.append((t, cur))
        t += bt

    t += 8 * bt0                                  # 前导空闲（无沿）
    for f in frames:
        for bit, phase in _frame_bits(f):
            emit(bit, (btd0 if phase == "d" else bt0) * scale)
        for _ in range(3 + int(idle_bits)):       # 帧间隔
            emit(1, bt0 * scale)
    return DigitalWave.from_segments(("CAN",), 1, segs, t_end=t)
