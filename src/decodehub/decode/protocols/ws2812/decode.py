"""WS2812/SK6812 单线 LED 链解码器（NRZ 高脉宽判 0/1；原理见同目录 README.md）。

要点：
- 每位 = 先高后低脉冲，按**高脉冲宽度**对照判决阈值判 0/1（跳变驱动，ADR-005）；
- 宽度落在判决死区（|高宽−阈值| ≤ dead_zone）→ ambiguous_bit 错误字段，
  数值仍按阈值照常解出（ADR-004：缺陷是事件字段，解码不中断）；
- ≥ reset_s 连续低电平 = 复位/锁存：分隔链与链尾，复位后 index 归零重开下一链；
- 采集尾剩余不足一个像素位组 → truncated 错误字段（部分值照常入事件）。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import Ws2812Event
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes

register_error_codes({"ambiguous_bit"})  # truncated 已在核心词表


@register
class Ws2812DecodeNode:
    TYPE = "ws2812_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "din": Param("str", default="", doc="数据 DIN 通道名（空 = 第一个通道）"),
        "t0h_s": Param("float_pos", default=0.35e-6,
                       doc="0 位高脉冲宽度 s（800kHz 族 ≈0.35µs；400kHz 族 ≈1.25µs）"),
        "t1h_s": Param("float_pos", default=0.7e-6,
                       doc="1 位高脉冲宽度 s（800kHz 族 ≈0.7µs；400kHz 族 ≈2.5µs）"),
        "threshold_s": Param("float", default=None,
                             doc="0/1 判决阈值 s；None = (T0H+T1H)/2"),
        "dead_zone_s": Param("float", default=None, lo=0,
                             doc="判决死区半宽 s（|高宽−阈值| ≤ 死区 → ambiguous_bit）；"
                                 "None = (T1H−T0H)/4"),
        "reset_s": Param("float_pos", default=50e-6,
                         doc="复位/锁存低电平时长下限 s（≥ 该时长的连续低电平分隔链）"),
        "order": Param("enum", default="grb", choices=("grb", "rgb"),
                       doc="线上字节序：grb（WS2812/SK6812 缺省）或 rgb"),
        "bits_per_pixel": Param("int", default=24, lo=24, hi=32,
                                doc="像素位宽：24（RGB）或 32（RGBW，SK6812）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        din = params["din"] or wave.channels[0]
        if din not in wave.channels:
            raise ValueError(f"通道 {din!r} 不存在；可用: {list(wave.channels)}")
        bpp = int(params["bits_per_pixel"])
        if bpp not in (24, 32):
            raise ValueError(f"bits_per_pixel 须为 24/32，得到 {bpp}")
        order = params["order"]
        if order not in ("grb", "rgb"):
            raise ValueError(f"order 须为 grb/rgb，得到 {order!r}")
        t0h = float(params["t0h_s"])
        t1h = float(params["t1h_s"])
        thr = params["threshold_s"]
        thr = (t0h + t1h) / 2.0 if thr is None else float(thr)
        dead = params["dead_zone_s"]
        dead = abs(t1h - t0h) / 4.0 if dead is None else float(dead)
        if dead < 0:
            raise ValueError(f"dead_zone_s 不能为负: {dead}")
        reset_s = float(params["reset_s"])

        times, levels = wave.edge_stream(din)
        t_end = float(wave.t_end)
        events: list[Ws2812Event] = []
        chain: list[tuple[int, bool, float, float]] = []  # (位值, 模糊?, 上升沿, 下降沿)
        state = {"pixel": 0}          # 链内像素序号（复位归零）
        pending_rise: float | None = None
        last_fall: float | None = None

        def emit_pixel(group: list[tuple[int, bool, float, float]],
                       truncated: bool) -> None:
            value = 0
            n_amb = 0
            for bitv, amb, _rise, _fall in group:
                value = (value << 1) | bitv
                n_amb += 1 if amb else 0
            nb = bpp // 8
            full_bytes = len(group) // 8
            byts = [(value >> (8 * (full_bytes - 1 - j))) & 0xFF
                    for j in range(full_bytes)]
            byts += [0] * (nb - full_bytes)          # 截断组：缺失低位字节补 0
            if order == "grb":
                g, r, b = byts[0], byts[1], byts[2]
            else:
                r, g, b = byts[0], byts[1], byts[2]
            w = byts[3] if bpp == 32 else None
            errors = ((["ambiguous_bit"] if n_amb else [])
                      + (["truncated"] if truncated else []))
            label = f"#{state['pixel']} {value:0{bpp // 4}X}"
            if truncated:
                label += f"·{len(group)}b"
            events.append(Ws2812Event(
                "ws2812.pixel", group[0][2], group[-1][3], label,
                errors=errors, ann_class=("err" if errors else "data"),
                index=state["pixel"], r=r, g=g, b=b, w=w, bits=bpp, value=value,
            ))
            state["pixel"] += 1

        def push_bit(bitv: int, amb: bool, rise: float, fall: float) -> None:
            chain.append((bitv, amb, rise, fall))
            if len(chain) == bpp:                    # 凑满一个像素即出事件
                emit_pixel(chain, truncated=False)
                chain.clear()

        def finish_chain() -> None:
            if chain:
                emit_pixel(chain, truncated=True)    # 剩余不足一位组 → truncated
                chain.clear()

        def latch(low_start: float, low_end: float) -> None:
            finish_chain()
            events.append(Ws2812Event(
                "ws2812.reset", low_start, low_end, "RESET", ann_class="stop",
            ))
            state["pixel"] = 0                       # 复位后重开下一链

        for k in range(times.size):
            t = float(times[k])
            if int(levels[k]) == 1:
                if last_fall is not None and (t - last_fall) >= reset_s:
                    latch(last_fall, t)              # 长低电平 = 复位/锁存
                pending_rise = t
            else:
                last_fall = t
                if pending_rise is not None:
                    width = t - pending_rise
                    push_bit(1 if width >= thr else 0,
                             abs(width - thr) <= dead,
                             pending_rise, t)
                    pending_rise = None

        if pending_rise is not None:                 # 采集尾悬挂高电平：冻结外推计一位
            width = t_end - pending_rise
            push_bit(1 if width >= thr else 0, abs(width - thr) <= dead,
                     pending_rise, t_end)
        if last_fall is not None and (t_end - last_fall) >= reset_s:
            latch(last_fall, t_end)                  # 链尾锁存（复位标到采集末）
        else:
            finish_chain()                           # 无锁存截尾：剩余位诚实标注

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
