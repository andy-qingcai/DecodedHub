"""Maxim/ADI 1-Wire 单线总线被动解码器。

协议事实（Maxim AN126「1-Wire Communication through Software」/ DS18B20 手册）：
- 单通道 DQ，开漏 + 上拉，空闲高电平，**LSB 先行**；
- 复位 = 主机拉低 ≥480µs 后释放；从机在释放后 15–60µs 内回 presence 低脉冲
  （60–240µs）；无 presence → ``no_presence`` 错误字段，解码继续；
- 写 0 = 拉低整个 60µs 时隙；写 1 = 拉低 1–15µs 后释放；读 = 主机拉低 ≥1µs
  起始后在 ≤15µs 处采样（从机拉低 = 0）；时隙间恢复 ≥1µs；Overdrive ÷10；
- 读时隙与写 1 在电气上不可区分（单线双向），方向由**命令上下文**推断：
  Match ROM(0x55) 后 64 位 = 主机写；Read ROM(0x33) 后 64 位 = 从机读；
  Search ROM(0xF0) 后 64×3 位 = (位, 补, 选择) 三元组流——按位记录、从每
  三元组首位恢复 ROM ID，不做树遍历；
- ROM ID = family 1B + 序列 6B + CRC8，LSB 先行；CRC-8 Dallas（poly 0x8C
  反射，init 0）覆盖 family+序列（线序位流）；错 → ``crc`` 错误字段。

解码错误是事件字段（ADR-004）：no_presence / crc / truncated。解码永不中断；
恢复点 = 复位（丢弃半字节/半 ROM，SWD 先例）或长空闲重同步（> gap_s）。
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ....shared.waves import DigitalWave
from .events import OnewireEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"no_presence"})

_CRC8_DALLAS_POLY = 0x8C  # x⁸+x⁵+x⁴+1（反射表示）

# ROM 命令 → (后续 64/192 位时隙方向, 位数)；Search 为 64×3 三元组
_ROM_CMDS = {0x33: ("read", 64), 0x55: ("write", 64), 0xF0: ("search", 192)}


def crc8_dallas(bits) -> int:
    """CRC-8 Dallas/Maxim（poly 0x8C 反射，init 0x00；线序 LSB 先行位流）。

    覆盖 ROM 的 family+序列（前 56 个线序位）。校验锚点：ASCII "123456789"
    （逐字节 LSB 先行展开）→ 0xA1（CRC-8/MAXIM 目录 check 值）。
    """
    crc = 0
    for b in bits:
        if (crc ^ (int(b) & 1)) & 1:
            crc = (crc >> 1) ^ _CRC8_DALLAS_POLY
        else:
            crc >>= 1
    return crc


def _lsb_val(bits) -> int:
    """线序位流（LSB 先行）→ 整数。"""
    v = 0
    for k, b in enumerate(bits):
        v |= (int(b) & 1) << k
    return v


def _rom_event(bits: list[int], t0: float, t1: float, direction: str,
               over_end: bool) -> OnewireEvent:
    """ROM 汇总事件：Match/Read ROM 取 64 位线序位流；Search ROM 每 3 位取
    首位（三元组 = 位/补/选择）。CRC-8 覆盖 family+序列，对最后 8 位。"""
    rom_bits = bits[0::3] if direction == "search" else bits
    rom = _lsb_val(rom_bits[:64])
    errors: list[str] = []
    if len(rom_bits) < 64 or over_end:
        errors.append("truncated")
    elif crc8_dallas(rom_bits[:56]) != _lsb_val(rom_bits[56:64]):
        errors.append("crc")
    label = f"ROM 0x{rom:016X}" + ("!" if errors else "")
    return OnewireEvent(
        "onewire.rom", t0, t1, label, errors=errors,
        ann_class="err" if errors else "data",
        value=rom, bits=list(bits), direction=direction,
        rom=rom, family=_lsb_val(rom_bits[:8]), serial=_lsb_val(rom_bits[8:56]),
    )


@register
class OnewireDecodeNode:
    TYPE = "onewire_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "dq": Param("str", default="", doc="DQ 通道名（空 = 第一个通道）"),
        "overdrive": Param("bool", default=False,
                           doc="Overdrive 模式（全部时序阈值 ÷10）"),
        "rst_low_s": Param("float", default=300e-6, lo=1e-6,
                           doc="复位判定的最短低电平（标准速率；spec ≥480µs）"),
        "slot_s": Param("float", default=60e-6, lo=1e-6,
                        doc="时隙长度（标准速率；spec 60µs）"),
        "sample_s": Param("float", default=15e-6, lo=0.0,
                          doc="时隙采样点（距时隙起始下降沿；spec ≤15µs）"),
        "presence_s": Param("float", default=70e-6, lo=0.0,
                            doc="复位释放后 presence 采样点（spec 窗口 60–240µs）"),
        "min_low_s": Param("float", default=2e-7, lo=0.0,
                           doc="毛刺门槛：更窄的低脉冲忽略不计槽（overdrive 自动 ÷10）"),
        "gap_s": Param("float", default=0.0, lo=0.0,
                       doc="时隙间空闲超过该值重同步（0 = 自动 10×slot_s）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        dq = params["dq"] or (names[0] if names else "")
        if not dq or dq not in names:
            raise ValueError(f"通道 {dq!r} 不存在；可用: {names}")
        div = 10.0 if params["overdrive"] else 1.0
        rst_thr = float(params["rst_low_s"]) / div
        slot = float(params["slot_s"]) / div
        samp = float(params["sample_s"]) / div
        pres = float(params["presence_s"]) / div
        min_low = float(params["min_low_s"]) / div
        gap_thr = (float(params["gap_s"]) / div if params["gap_s"] > 0
                   else 10.0 * slot)

        times, levels = wave.edge_stream(dq)
        n = len(times)
        t_end = float(wave.t_end)

        events: list[OnewireEvent] = []
        buf: list[int] = []       # 字节位缓冲（线序，8 位一收）
        buf_bad = False           # 缓冲内有采样点越过信号视界
        buf_t0 = 0.0
        prev_fall: float | None = None
        rom_dir = ""              # "" = 无 ROM 窗口；read/write/search
        rom_need = 0
        rom_bits: list[int] = []
        rom_bad = False
        rom_t0 = 0.0

        i = 0
        while i < n:
            t = float(times[i])
            if levels[i] == 1:
                i += 1
                continue
            # 下降沿 → 找下一个上升沿定低脉冲宽度
            j = i + 1
            while j < n and levels[j] == 0:
                j += 1
            t_rise = float(times[j]) if j < n else t_end
            low_d = t_rise - t
            if low_d < min_low:            # 毛刺：忽略不计槽
                i = j + 1
                continue

            if low_d >= rst_thr:           # ---- 复位 + presence ----
                pres_t = t_rise + pres
                presence = bool(pres_t <= t_end
                                and wave.level_at(dq, pres_t) == 0)
                errors = [] if presence else ["no_presence"]
                if pres_t > t_end:
                    errors.append("truncated")   # 采集在 presence 窗口前结束
                if presence:
                    k = int(np.searchsorted(times, pres_t, side="right"))
                    p_idx = next((x for x in range(k, n) if levels[x] == 1), None)
                    ev_end = float(times[p_idx]) if p_idx is not None else t_end
                    stop = p_idx if p_idx is not None else n
                else:
                    ev_end = min(pres_t, t_end)
                    stop = int(np.searchsorted(times, pres_t, side="left"))
                events.append(OnewireEvent(
                    "onewire.reset", t, ev_end,
                    "复位 presence" if presence else "复位 无应答",
                    errors=errors, ann_class="start" if not errors else "err",
                    presence=presence, low_s=low_d))
                # 复位丢弃半字节/半 ROM（重同步点，SWD 先例）
                buf, buf_bad, prev_fall = [], False, None
                rom_dir, rom_need, rom_bits, rom_bad = "", 0, [], False
                i = stop
                continue

            # ---- 时隙：fall + sample_s 处采样（跳变驱动，不重采样，ADR-005）----
            sample_t = t + samp
            bit = wave.level_at(dq, sample_t)
            over = sample_t > t_end
            # 长空闲 → 新事务重同步：丢弃半字节与未收满的 ROM 窗口
            if prev_fall is not None and (t - prev_fall - slot) > gap_thr:
                buf, buf_bad, prev_fall = [], False, None
                rom_dir, rom_need, rom_bits, rom_bad = "", 0, [], False
            if not buf:
                buf_t0 = t
            if rom_need and not rom_bits:
                rom_t0 = t
            direction = rom_dir or "write"
            buf.append(bit)
            buf_bad = buf_bad or over
            if rom_need:
                rom_bits.append(bit)
                rom_bad = rom_bad or over
            prev_fall = t
            i = j                          # 从本时隙低脉冲结束沿继续扫描
            if len(buf) == 8:
                value = _lsb_val(buf)
                events.append(OnewireEvent(
                    "onewire.byte", buf_t0, t + slot,
                    f"{direction} 0x{value:02X}",
                    errors=["truncated"] if buf_bad else [],
                    ann_class="err" if buf_bad else "data",
                    value=value, bits=list(buf), direction=direction))
                if rom_need and len(rom_bits) == rom_need:
                    events.append(_rom_event(rom_bits, rom_t0, t + slot,
                                             rom_dir, rom_bad))
                    rom_dir, rom_need, rom_bits, rom_bad = "", 0, [], False
                elif not rom_need and direction == "write" and value in _ROM_CMDS:
                    rom_dir, rom_need = _ROM_CMDS[value]
                    rom_bits = []
                buf, buf_bad = [], False

        # 采集结束仍有半包 → truncated 事件（ADR-004：缺陷是字段不是异常）
        tail_end = (prev_fall + slot) if prev_fall is not None else t_end
        if rom_need and rom_bits:
            events.append(_rom_event(rom_bits, rom_t0, tail_end, rom_dir, True))
        elif buf:
            events.append(OnewireEvent(
                "onewire.byte", buf_t0, tail_end,
                f"{rom_dir or 'write'} 0x{_lsb_val(buf):02X}+{len(buf)}",
                errors=["truncated"], ann_class="err",
                value=_lsb_val(buf), bits=list(buf),
                direction=rom_dir or "write"))

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
