"""JTAG 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

TAP 操作序列 → TCK/TMS/TDI(/TDO) 数字波形。每时钟 = 下降沿驱动（host 驱动
TMS/TDI、target 驱动 TDO）+ 半周期后上升沿。扫描操作假设当前处于
Run-Test/Idle；reset 操作为 5 拍 TMS=1 + 1 拍 TMS=0（TLR→RTI），保证后续
扫描的起点确定。扰动入口：{"idle": n} 插入空闲、freq 变速；JTAG 无校验位，
错误样本（截断/中途起采）由测试直接裁剪波形构造。
"""

from __future__ import annotations

from ....shared.waves import DigitalWave


def encode_jtag(
    ops,
    *,
    freq: float = 1e6,
    lead_clocks: int = 4,
) -> DigitalWave:
    """TAP 操作列表 → JTAG 数字波形（通道 TCK, TMS, TDI[, TDO]）。

    ops 每项：
    - {"reset": True}——5 拍 TMS=1 进 Test-Logic-Reset，随后 1 拍 TMS=0 回 RTI；
    - {"idle": 时钟数}——Run-Test/Idle 停留；
    - {"scan": "ir"|"dr", "length", "tdi", "tdo": 可选, "pause_after": 可选}
      ——从 RTI 出发的指令/数据寄存器扫描；tdi/tdo 数值按 SVF 惯例
      （线上首 bit = LSB）逐位移出；pause_after 指定在该位后进 Pause 暂停
      （Shift→Exit1→Pause→Exit2→Shift）再续移；tdo 缺省不发 TDO 通道。
    """
    half = 0.5 / freq
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"TCK": 0, "TMS": 1, "TDI": 0, "TDO": 1}
    t = 0.0
    has_tdo = any("tdo" in op for op in ops if "scan" in op)

    def set_(**kw) -> None:
        nonlocal t
        t += half
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(tms: int, tdi: int = 0, tdo: int = 1) -> None:
        if not has_tdo:
            set_(TMS=tms, TDI=tdi, TCK=0)
            set_(TCK=1)
        else:
            set_(TMS=tms, TDI=tdi, TDO=tdo, TCK=0)
            set_(TCK=1)

    def tdo_bit(tdo_v: int | None, k: int) -> int:
        return ((tdo_v >> k) & 1) if tdo_v is not None else 1

    for _ in range(lead_clocks):
        clock(0)                     # RTI 空闲

    for op in ops:
        if "reset" in op:
            for _ in range(5):
                clock(1)             # 任意状态 → TLR
            clock(0)                 # TLR → RTI
        elif "idle" in op:
            for _ in range(int(op["idle"])):
                clock(0)
        elif "scan" in op:
            reg, n = op["scan"], int(op["length"])
            tdv = int(op["tdi"])
            tdo_v = op.get("tdo")
            if reg == "dr":
                clock(1)             # RTI → Select-DR
                clock(0)             # → Capture-DR
            else:
                clock(1)             # → Select-DR
                clock(1)             # → Select-IR
                clock(0)             # → Capture-IR
            pause_at = op.get("pause_after")
            if n == 0:
                clock(1)             # Capture 期，TMS=1 → Exit1（零位移扫描）
            else:
                clock(0)             # Capture 期（末沿并行装载 → Shift）
                for k in range(n):
                    tms = 1 if (k == n - 1 or k == pause_at) else 0
                    clock(tms, (tdv >> k) & 1, tdo_bit(tdo_v, k))
                    if pause_at is not None and k == pause_at and k != n - 1:
                        clock(0)     # Exit1 → Pause
                        clock(1)     # Pause → Exit2
                        clock(0)     # Exit2 → Shift（此沿不移位）
            clock(1)                 # Exit1 → Update
            clock(0)                 # Update → RTI

    segs = [(tt, (st["TCK"] << 0) | (st["TMS"] << 1) | (st["TDI"] << 2)
             | (st["TDO"] << 3)) for tt, st in snaps]
    channels = ("TCK", "TMS", "TDI") if not has_tdo else ("TCK", "TMS", "TDI", "TDO")
    return DigitalWave.from_segments(list(channels), 0b0000, segs, t_end=t)
