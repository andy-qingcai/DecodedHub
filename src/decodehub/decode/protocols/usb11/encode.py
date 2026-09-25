"""USB 1.1 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

语义包列表 → SYNC + 位填充 + NRZI + EOP → D+/D− 双通道差分波形
（只记录变化沿，经 ``DigitalWave.from_segments`` 压缩）。
暴露扰动参数供测试注入真实缺陷：``stuff_error`` / ``corrupt_crc`` /
``corrupt_pid`` / ``no_eop`` / ``drift_ppm``。
"""

from __future__ import annotations

from ....shared.waves import DigitalWave
from .bitops import (J, K, SE0, NOMINAL_BIT_T, PID_NIBBLE, crc16, crc5,
                     line_levels, lsb_bits, msb_bits)

_SYNC = [K, J, K, J, K, J, K, K]          # KJKJKJKK（00000001 的 NRZI 线码）
_DEFAULT_PID = {"token": "IN", "sof": "SOF", "data": "DATA0", "handshake": "ACK"}


def _packet_bits(p: dict, *, corrupt_crc, corrupt_pid: bool) -> list[int]:
    """语义包 → 填充前的线上位流（SYNC 之后、EOP 之前，PID 起 LSB 先行）。"""
    ptype = p.get("type")
    if ptype not in _DEFAULT_PID:
        raise ValueError(f"未知包类型 {ptype!r}（token/sof/data/handshake）")
    pid_name = p.get("pid") or _DEFAULT_PID[ptype]
    nib = PID_NIBBLE.get(pid_name)
    if nib is None:
        raise ValueError(f"未知 PID {pid_name!r}")
    byte = nib | (~nib & 0xF) << 4
    if corrupt_pid or p.get("pid_error"):
        byte ^= 0x10                       # 翻转反码半字节 LSB → 反码校验失败
    bits = lsb_bits(byte, 8)
    cc = p.get("corrupt_crc", corrupt_crc)

    if ptype == "token":
        if pid_name not in ("IN", "OUT", "SETUP"):
            raise ValueError(f"token 包 PID 须为 IN/OUT/SETUP，得 {pid_name!r}")
        addr, endp = int(p.get("addr", 0)), int(p.get("endp", 0))
        if not 0 <= addr <= 127:
            raise ValueError(f"addr 须为 0..127，得 {addr}")
        if not 0 <= endp <= 15:
            raise ValueError(f"endp 须为 0..15，得 {endp}")
        field = lsb_bits(addr, 7) + lsb_bits(endp, 4)   # addr[6:0]+endp[3:0]，LSB 先行
        crc = ~crc5(field) & 0x1F
        if cc == "crc5":
            crc ^= 1
        bits += field + msb_bits(crc, 5)                # CRC5 取反后 MSB 先行
    elif ptype == "sof":
        frame = int(p.get("frame", 0))
        if not 0 <= frame <= 2047:
            raise ValueError(f"frame 须为 0..2047，得 {frame}")
        field = lsb_bits(frame, 11)
        crc = ~crc5(field) & 0x1F
        if cc == "crc5":
            crc ^= 1
        bits += field + msb_bits(crc, 5)
    elif ptype == "data":
        if pid_name not in ("DATA0", "DATA1", "DATA2", "MDATA"):
            raise ValueError(f"data 包 PID 须为 DATA0/DATA1/DATA2/MDATA，得 {pid_name!r}")
        data = list(p.get("data") or [])
        if len(data) > 1023:
            raise ValueError(f"data 包负载须 0..1023 字节，得 {len(data)}")
        payload: list[int] = []
        for b in data:
            if not 0 <= int(b) <= 255:
                raise ValueError(f"数据字节越界: {b!r}")
            payload += lsb_bits(int(b), 8)              # 每字节 LSB 先行
        crc = ~crc16(payload) & 0xFFFF
        if cc == "crc16":
            crc ^= 1
        bits += payload + msb_bits(crc, 16)             # CRC16 取反后 MSB 先行
    else:                                               # handshake：PID 即整包
        if pid_name not in ("ACK", "NAK", "STALL", "NYET", "PRE"):
            raise ValueError(
                f"handshake 包 PID 须为 ACK/NAK/STALL/NYET/PRE，得 {pid_name!r}")
    return bits


def _stuff(bits: list[int]) -> tuple[list[int], list[int]]:
    """6 连 1 后插一颗 0（PID..CRC 域，含域末 6 连同的尾随填充位）。

    返回 (填充后位流, 填充位下标列表)。
    """
    out: list[int] = []
    pos: list[int] = []
    run = 0
    for b in bits:
        if run == 6:
            pos.append(len(out))
            out.append(0)
            run = 0
        out.append(b)
        run = run + 1 if b == 1 else 0
    if run == 6:                           # 域末 6 连同 → CRC 后仍需填充位
        pos.append(len(out))
        out.append(0)
    return out, pos


def encode_usb11(
    packets,
    *,
    speed: str = "fs",
    stuff_error: bool = False,
    corrupt_crc: str | None = None,
    corrupt_pid: bool = False,
    no_eop: bool = False,
    idle_bits: int = 2,
    drift_ppm: float = 0.0,
) -> DigitalWave:
    """语义包列表 → USB 差分双通道波形（通道 "D+"/"D-"，仅记录变化沿）。

    packets 每项：
      {"type": "token", "pid": "IN"|"OUT"|"SETUP", "addr": 0..127, "endp": 0..15}
      {"type": "sof", "frame": 0..2047}
      {"type": "data", "pid": "DATA0"(缺省)|"DATA1"|"DATA2"|"MDATA",
       "data": bytes|list[int]}                       # 0..1023 字节
      {"type": "handshake", "pid": "ACK"|"NAK"|"STALL"|"NYET"|"PRE"}
    扰动：``stuff_error`` 撤掉首个填充位（须构造首个填充位后随 1 的负载，如
    含 0x7F 字节，接收端才见 6 连 1 后非 0 → bitstuff）；``corrupt_crc`` =
    "crc5"|"crc16" 翻转对应 CRC 域上线值 LSB（无该域的包不受影响）；
    ``corrupt_pid`` 翻转 PID 反码半字节 LSB；``no_eop`` 省略 EOP 的 SE0；
    ``idle_bits`` 帧间额外空闲位（基线 2 位帧间隔）；``drift_ppm`` 按包整体
    缩放位时间（解码端逐包由 SYNC 重估位时间，应被吸收）。
    ``stuff_error`` / ``no_eop`` / ``corrupt_crc`` / ``pid_error`` 均可按包
    覆盖（包字典同名键优先）。
    """
    if speed not in NOMINAL_BIT_T:
        raise ValueError(f"speed 须为 fs/ls，得 {speed!r}")
    fs = speed == "fs"
    bt0 = NOMINAL_BIT_T[speed]
    scale = 1.0 + drift_ppm * 1e-6
    segs: list[tuple[float, int]] = []
    lv = line_levels(J, fs)
    cur_snap = lv[0] | lv[1] << 1
    t = 0.0

    def emit(state: int, dur: float) -> None:
        nonlocal t, cur_snap
        l = line_levels(state, fs)
        snap = l[0] | l[1] << 1
        if snap != cur_snap:
            segs.append((t, snap))
            cur_snap = snap
        t += dur

    for _ in range(4):                         # 前导空闲（J，无沿，仅定标度）
        emit(J, bt0 * scale)
    for p in packets:
        bits = _packet_bits(p, corrupt_crc=corrupt_crc, corrupt_pid=corrupt_pid)
        stuffed, pos = _stuff(bits)
        if (p.get("stuff_error", stuff_error)) and pos:
            del stuffed[pos[0]]                # 撤掉首个填充位 → 6 连 1 后非 0
        states = list(_SYNC)                   # SYNC 8 位（含末位保持 K）
        cur = K
        for b in stuffed:                      # PID..CRC：NRZI（0 翻转 / 1 保持）
            if b == 0:
                cur = J if cur == K else K
            states.append(cur)
        dur = bt0 * scale
        for s in states:
            emit(s, dur)
        if not p.get("no_eop", no_eop):
            emit(SE0, dur)                     # EOP：SE0 × 2 位时间（回 J 由帧间空闲承担）
            emit(SE0, dur)
        for _ in range(2 + int(idle_bits)):    # 帧间隔（首段 J 即 EOP 尾）
            emit(J, dur)
    return DigitalWave.from_segments(("D+", "D-"), lv[0] | lv[1] << 1,
                                     segs, t_end=t)
