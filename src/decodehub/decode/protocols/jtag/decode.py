"""IEEE 1149.1 JTAG（TAP）被动解码器。

协议事实（IEEE Std 1149.1 Test Access Port；TI "IEEE Std 1149.1 (JTAG)
Testability Primer" Figure 3-3 / §3）：
- 四线：TCK（host 驱动时钟）、TMS、TDI（host 驱动）、TDO（target 驱动，可选
  解码）；TMS/TDI 在 TCK 上升沿采样，TDO 在下降沿变化、同一上升沿被采样——
  全部信号统一在上升沿读取（spec 固定，无 sample_edge 参数，swd 不同）；
- 16 状态 TAP 状态机（_TAP 表逐边对齐 Figure 3-3）：TMS 连续 5 个 TCK 高电平
  从任意状态进入 Test-Logic-Reset（TLR）；
- 移位扫描：Capture-DR/IR 装载移位寄存器 → Shift-DR/IR 逐位移位（本沿仍在
  Shift 即收 1 位 TDI，TDO 同沿采样）→ Exit1 → [Pause ⇄ Exit2 可暂停续移] →
  Update-DR/IR 输出；暂停期间缓冲保持，一次扫描合并为一个事件；
- 线序：SVF/UrJTAG 惯例，线上首 bit = 值的 LSB（tdi/tdo 数值按此组装，
  tdi_bits/tdo_bits 保留原始线序）。

初始状态假设 Run-Test/Idle（README 已知边界）：若采集自扫描中段开始，首个
扫描可能误归属，直至首个 TLR 复位后与真实状态收敛（5 拍 TMS=1 从任意解码
状态收敛到 TLR，状态机表保证）。

解码错误是事件字段（ADR-004）：truncated（采集尾残扫描）。复位打断的开放
扫描静默丢弃（swd reset 先例）。解码永不中断。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import JtagEvent
from ...graph import Param
from ...registry import register

# TAP 16 状态
_TLR, _RTI, _SELDR, _SELIR, _CAPDR, _SHDR, _EX1DR, _PADR, _EX2DR, _UPDDR, \
    _CAPIR, _SHIR, _EX1IR, _PADIR, _EX2IR, _UPDIR = range(16)

# TAP[状态][tms] → 下一状态（逐边对齐 TI Primer Figure 3-3）
_TAP = {
    _TLR:   (_RTI, _TLR),
    _RTI:   (_RTI, _SELDR),
    _SELDR: (_CAPDR, _SELIR),
    _SELIR: (_CAPIR, _TLR),
    _CAPDR: (_SHDR, _EX1DR),
    _SHDR:  (_SHDR, _EX1DR),
    _EX1DR: (_PADR, _UPDDR),
    _PADR:  (_PADR, _EX2DR),
    _EX2DR: (_SHDR, _UPDDR),
    _UPDDR: (_RTI, _SELDR),
    _CAPIR: (_SHIR, _EX1IR),
    _SHIR:  (_SHIR, _EX1IR),
    _EX1IR: (_PADIR, _UPDIR),
    _PADIR: (_PADIR, _EX2IR),
    _EX2IR: (_SHIR, _UPDIR),
    _UPDIR: (_RTI, _SELDR),
}

_SHIFT = {_SHDR: "dr", _SHIR: "ir"}
_CAPTURE = {_CAPDR: "dr", _CAPIR: "ir"}
_UPDATE = {_UPDDR: "dr", _UPDIR: "ir"}


@register
class JtagDecodeNode:
    TYPE = "jtag_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "clk": Param("str", default="", doc="TCK 通道名（空 = 第 1 通道）"),
        "tms": Param("str", default="", doc="TMS 通道名（空 = 第 2 通道）"),
        "tdi": Param("str", default="", doc="TDI 通道名（空 = 第 3 通道）"),
        "tdo": Param("str", default="",
                     doc="TDO 通道名（空 = 不解码 TDO；工具锁源时自动映射第 4 通道）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        clk = params["clk"] or (names[0] if names else "")
        tms = params["tms"] or (names[1] if len(names) > 1 else "")
        tdi = params["tdi"] or (names[2] if len(names) > 2 else "")
        tdo = params["tdo"] or (names[3] if len(names) > 3 else "")
        for n in (clk, tms, tdi):
            if n and n not in names:
                raise ValueError(f"通道 {n!r} 不存在；可用: {names}")
        if tdo and tdo not in names:
            raise ValueError(f"通道 {tdo!r} 不存在；可用: {names}")
        if not clk or not tms or not tdi:
            raise ValueError("缺少 TDI 通道；JTAG 需要 TCK + TMS + TDI 三个数字通道")
        if len({clk, tms, tdi}) != 3:
            raise ValueError(f"TCK/TMS/TDI 不能是同一通道 {(clk, tms, tdi)}")
        if tdo and tdo in (clk, tms, tdi):
            raise ValueError(f"TDO 与 TCK/TMS/TDI 不能是同一通道 {tdo!r}")

        clk_t, clk_lv = wave.edge_stream(clk)
        times = [float(t) for t in clk_t[clk_lv == 1]]   # 统一上升沿采样
        has_tdo = bool(tdo)

        events: list[JtagEvent] = []
        state = _RTI                 # 初始假设（README 已知边界）
        t_prev = times[0] if times else wave.t_start
        scan_reg = ""                # 开放扫描："ir"/"dr"/""
        scan_t0 = 0.0
        tdi_bits: list[int] = []
        tdo_bits: list[int] | None = [] if has_tdo else None

        for t in times:
            tms_v = wave.level_at(tms, t)
            tdi_v = wave.level_at(tdi, t)
            nxt = _TAP[state][tms_v]
            if state in _SHIFT:      # 本沿仍在 Shift：移 1 位（含退出沿）
                tdi_bits.append(tdi_v)
                if tdo_bits is not None:
                    tdo_bits.append(wave.level_at(tdo, t))
            if nxt in _UPDATE and scan_reg:
                events.append(_scan_event(scan_reg, tdi_bits, tdo_bits, scan_t0, t))
                scan_reg = ""
            if nxt in _CAPTURE:
                scan_reg = _CAPTURE[nxt]
                scan_t0 = t
                tdi_bits = []
                tdo_bits = [] if tdo_bits is not None else None
            if nxt == _TLR and state != _TLR:
                events.append(JtagEvent(
                    "jtag.reset", t_prev, t,
                    "TAP 复位（→ Test-Logic-Reset）", ann_class="warn"))
                scan_reg = ""        # 复位打断的扫描静默丢弃（ADR-004/swd 先例）
            state = nxt
            t_prev = t

        if scan_reg:                 # 采集尾残扫描 → truncated（ADR-004）
            events.append(JtagEvent(
                "jtag.warn", scan_t0, t_prev,
                f"{scan_reg.upper()} 扫描截断（{len(tdi_bits)} 位已移入）",
                errors=["truncated"], ann_class="warn"))

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}


def _pack(bits: list[int]) -> int:
    """线序位 → 数值：首 bit = LSB（SVF/UrJTAG 惯例）。"""
    v = 0
    for k, b in enumerate(bits):
        v |= (b & 1) << k
    return v


def _scan_event(reg: str, tdi_bits: list[int], tdo_bits: list[int] | None,
                t0: float, t1: float) -> JtagEvent:
    tdi = _pack(tdi_bits)
    tdo = _pack(tdo_bits) if tdo_bits is not None else None
    n = len(tdi_bits)
    label = f"{reg.upper()}[{n}] TDI=0x{tdi:X}"
    if tdo is not None:
        label += f" TDO=0x{tdo:X}"
    return JtagEvent(f"jtag.{reg}_scan", t0, t1, label, reg=reg, length=n,
                     tdi=tdi, tdo=tdo, tdi_bits=list(tdi_bits),
                     tdo_bits=list(tdo_bits) if tdo_bits is not None else None)
