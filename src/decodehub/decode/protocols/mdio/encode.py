"""MDIO 合成编码器（往返测试的编码方向；原理见同目录 README.md）。"""

from __future__ import annotations

import numpy as np

from ....shared.waves import DigitalWave

_ST_BITS = {"c22": (0, 1), "c45": (0, 0)}
_OP_BITS = {
    "c22": {"write": (0, 1), "read": (1, 0)},
    "c45": {"address": (0, 0), "write": (0, 1), "read": (1, 1), "postread": (1, 0)},
}
_OP_ALIASES = {"r": "read", "w": "write", "addr": "address"}
# 读类帧（read/postread）：TA 为两周期 turn-around（从机随后驱动数据）
_READ_LIKE = ("read", "postread")
_HOST_TA = (1, 0)   # 主机驱动 TA 规范值 10
_Z_TA = (1, 1)      # Z 两周期按上拉 1 建模（无真实三态，见 README 信号模型）


def _norm_op(clause: str, op) -> str:
    o = _OP_ALIASES.get(str(op).strip().lower(), str(op).strip().lower())
    if o not in _OP_BITS[clause]:
        raise ValueError(f"{clause} 不支持操作 {op!r}；可用: {sorted(_OP_BITS[clause])}")
    return o


def _item(raw, clause: str):
    """事务归一：四元组 (op, addr1, addr2, data) 或等义 dict（可带 st_error /
    op_error / ta_error 单项扰动键）。"""
    if isinstance(raw, dict):
        d = dict(raw)
        op = _norm_op(clause, d["op"])
        a1, a2, data = int(d["addr1"]), int(d["addr2"]), int(d["data"])
        flags = tuple(bool(d.get(k, False))
                      for k in ("st_error", "op_error", "ta_error"))
    else:
        op, a1, a2, data = raw
        op = _norm_op(clause, op)
        a1, a2, data = int(a1), int(a2), int(data)
        flags = (False, False, False)
    for name, v, hi in (("addr1", a1, 0x1F), ("addr2", a2, 0x1F), ("data", data, 0xFFFF)):
        if not 0 <= v <= hi:
            raise ValueError(f"{name}={v} 超出 5/16 位字段范围（0..{hi:#x}）")
    return op, a1, a2, data, flags


def _msb(value: int, n: int) -> list[int]:
    """整数 → n 位 MSB 先行线序（MDIO 全字段 MSB 先行）。"""
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def encode_mdio(
    transactions,
    *,
    clause: str = "c22",
    preamble: int = 32,
    freq: float = 1e6,
    idle_bits: int = 0,
    read_values=None,
    jitter_ui: float = 0.0,
    st_error: bool = False,
    op_error: bool = False,
    ta_error: bool = False,
) -> DigitalWave:
    """语义事务列表 → MDC+MDIO 双通道数字波形（通道 "MDC","MDIO"）。

    transactions 每项：(op, addr1, addr2, data)——c22 为 (read/write, PHYAD,
    REGAD, data)；c45 为 (address/write/read/postread, PRTAD, DEVAD, data)，
    address 帧（寄存器指针写入）与随后的数据帧是两个独立事务，与被动解码
    端看到的两个独立帧一一对应。也可传等义 dict 以携带单项扰动键
    ``st_error / op_error / ta_error``（覆盖全局同名参数）。

    clause        "c22" | "c45"（帧型由 ST 位区分，编码端按此展开）。
    preamble      帧前导 1 的个数（spec 32；0 = 无 preamble 帧）。
    freq          MDC 频率 Hz（占空比恒 50%；解码不假设占空比）。
    idle_bits     帧间追加的空闲 1 时钟数（preamble 已提供隔离，缺省 0）。
    read_values   读类帧从机返回值：None = 直接用事务自带 data 字段；列表/
                  元组 = 按读帧出现顺序逐个消费，耗尽后回退 data 字段。
    jitter_ui     每个跳变沿 ±0.2 UI 交替代动（确定性的，无随机数），模拟
                  采样相位误差；≤0.2 UI 内解码应零误差。
    st_error      翻转 ST 第二位（c22: 01→00；c45: 00→01）——非法 ST 样本。
    op_error      翻转 OP 第二位（c22 写 01→00 非法）——非法 OP 样本。
    ta_error      主机驱动 TA 翻转为 00——TA 校验失败样本。

    往返简化（README「编码器」小节）：无真实三态——读类帧 TA 按 Z=上拉 1
    驱动、数据段按期望读值由"从机"持续驱动；MDC 下降沿驱动 MDIO、上升沿
    为解码采样点。仅记录变化沿，经 ``DigitalWave.from_segments`` 压缩。
    """
    if clause not in _ST_BITS:
        raise ValueError(f"clause 必须是 c22/c45，得到 {clause!r}")
    if preamble < 0:
        raise ValueError(f"preamble 不能为负，得到 {preamble}")
    rv_iter = iter(read_values) if isinstance(read_values, (list, tuple)) else None

    half = 0.5 / freq
    cur = {"CLK": 0, "DIO": 1}
    snaps: list[tuple[float, dict[str, int]]] = []
    t = 0.0

    def set_(dt: float, **kw) -> None:
        nonlocal t
        t += dt
        cur.update(kw)
        snaps.append((t, dict(cur)))

    def clock(bit: int) -> None:
        """一个 MDC 周期：下降沿驱动 MDIO，上升沿 = 解码采样点。"""
        set_(half, DIO=bit, CLK=0)
        set_(half, CLK=1)

    for raw in transactions:
        op, a1, a2, data, (st_bad, op_bad, ta_bad) = _item(raw, clause)
        st_bad = st_bad or st_error
        op_bad = op_bad or op_error
        ta_bad = ta_bad or ta_error
        st_bits = _ST_BITS[clause]
        if st_bad:
            st_bits = (st_bits[0], st_bits[1] ^ 1)
        op_bits = _OP_BITS[clause][op]
        if op_bad:
            op_bits = (op_bits[0], op_bits[1] ^ 1)
        ta_bits = _HOST_TA
        if ta_bad:
            ta_bits = (0, 0)

        bits = [1] * int(preamble) + list(st_bits) + list(op_bits)
        bits += _msb(a1, 5) + _msb(a2, 5)
        if op in _READ_LIKE:
            value = next(rv_iter, None) if rv_iter is not None else None
            if value is None:
                value = data
            bits += list(_Z_TA) + _msb(int(value) & 0xFFFF, 16)
        else:
            bits += list(ta_bits) + _msb(data & 0xFFFF, 16)
        for b in bits:
            clock(b)
        for _ in range(int(idle_bits)):
            clock(1)

    segs = [(tt, (st["CLK"] << 0) | (st["DIO"] << 1)) for tt, st in snaps]
    if jitter_ui > 0:
        times = np.array([s[0] for s in segs], dtype=np.float64)
        levels = np.array([s[1] for s in segs], dtype=np.uint32)
        delta = np.where(np.arange(times.size) % 2 == 0, 0.2, -0.2) \
            * float(jitter_ui) / freq
        times = np.maximum.accumulate(times + delta)   # 保持单调
        segs = list(zip(times.tolist(), levels.tolist()))
    return DigitalWave.from_segments(("MDC", "MDIO"), 0b10, segs, t_end=t)
