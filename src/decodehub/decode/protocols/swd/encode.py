"""SWD 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

from ....shared.waves import DigitalWave

_ACK_BITS = {"ok": (1, 0, 0), "wait": (0, 1, 0), "fault": (0, 0, 1)}
# JTAG→SWD 切换序列 0xE79E（IHI0031 B4.3.3，线序 = MSB 先行）
_JTAG_MAGIC = (1, 1, 1, 0, 0, 1, 1, 1, 1, 0, 0, 1, 1, 1, 1, 0)


def _even_parity(value: int, n: int) -> int:
    """n 位值的偶校验位（IHI0031 B4.2.2）：被校验位 1 的个数为奇 → 返回 1，
    含校验位后总 1 数为偶。"""
    return bin(value & ((1 << n) - 1)).count("1") % 2


def encode_swd(
    packets,
    *,
    freq: float = 1e6,
    idle_clocks: int = 2,
    lead_clocks: int = 4,
    req_parity_error: bool = False,
    data_parity_error: bool = False,
) -> DigitalWave:
    """语义包列表 → SWD 数字波形（通道 SWCLK, SWDIO）。

    packets 每项：{apndp, rnw, addr(字节地址 0x0/0x4/0x8/0xC), ack, data}；
    可选 "reset"：包前置 line reset 的时钟数（复位后自动补空闲，给出干净
    的下一包起始边界）；可选 "jtag_to_swd"：包前置附着序列的 TAP 复位高
    时钟数（0 = 裸魔数，无前导高游程），随后发 16 位魔数 0xE79E 并补空闲；
    ack 可为名称（"ok"/"wait"/"fault"）或 0..7 原始码。
    req_parity_error / data_parity_error 翻转对应校验位，制造错误样本。
    """
    half = 0.5 / freq
    snaps: list[tuple[float, dict[str, int]]] = []
    cur = {"CLK": 0, "DIO": 0}
    t = 0.0

    def set_(dt: float, **kw) -> None:
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(bit: int | None) -> None:
        """一个 SWCLK 周期：下降沿驱动 bit（None = turnaround，SWDIO 保持）。"""
        if bit is None:
            set_(half, CLK=0)
        else:
            set_(half, DIO=bit, CLK=0)
        set_(half, CLK=1)

    for _ in range(lead_clocks):
        clock(0)

    for p in packets:
        for _ in range(int(p.get("reset", 0))):
            clock(1)                       # line reset：SWDIO 连续高
        if p.get("reset"):
            for _ in range(max(2, int(idle_clocks))):
                clock(0)
        if "jtag_to_swd" in p:             # 附着序列：TAP 复位高 + 魔数（线序 MSB 先行）
            for _ in range(int(p["jtag_to_swd"])):
                clock(1)
            for b in _JTAG_MAGIC:
                clock(b)
            for _ in range(max(2, int(idle_clocks))):
                clock(0)
        apndp, rnw = int(p["apndp"]), int(p["rnw"])
        addr = int(p["addr"]) >> 2         # 字节地址 → A[3:2] 字段
        fields = apndp | (rnw << 1) | ((addr & 1) << 2) | (((addr >> 1) & 1) << 3)
        req_bad = 1 if p.get("req_parity_error", req_parity_error) else 0
        dat_bad = 1 if p.get("data_parity_error", data_parity_error) else 0
        p_bit = _even_parity(fields, 4) ^ req_bad
        for b in (1, apndp, rnw, addr & 1, (addr >> 1) & 1, p_bit, 0, 1):
            clock(b)
        clock(None)                        # 请求 → ACK turnaround
        ack = p.get("ack", "ok")
        bits = (_ACK_BITS[ack] if isinstance(ack, str)
                else tuple((int(ack) >> k) & 1 for k in range(3)))
        for b in bits:
            clock(b)
        if bits == (1, 0, 0):              # ACK=OK 才有数据相
            if not rnw:
                clock(None)                # 写：ACK 后再 turnaround 换 host 驱动
            data = int(p.get("data") or 0)
            par = _even_parity(data, 32) ^ dat_bad
            for k in range(32):
                clock((data >> k) & 1)
            clock(par)
            if rnw:
                clock(None)                # 读：目标驱动结束后交还总线
        for _ in range(int(idle_clocks)):
            clock(0)

    segs = [(tt, (st["CLK"] << 0) | (st["DIO"] << 1)) for tt, st in snaps]
    return DigitalWave.from_segments(("SWCLK", "SWDIO"), 0b00, segs, t_end=t)
