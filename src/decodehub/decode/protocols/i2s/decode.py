"""I2S 被动解码器（Philips 标准 / 左对齐 / 右对齐）。

协议事实（Philips/NXP I2S 规范及常见器件变体）：
- 三线同步：SCK/BCLK 连续位时钟、WS/LRCLK 字选择（0=左声道、1=右声道——
  部分 LJ/RJ 器件反相，``ws_low_left`` 参数化）、SD 串行数据 MSB 先行；
- 接收机在 SCK **上升沿**采样；WS 于 SCK 下降沿翻转；槽 = 两次 WS 翻转
  之间的位周期，槽宽 = 槽内上升沿数；
- 对齐格式：``i2s``（Philips 标准）WS 翻转**领先 MSB 一个时钟**——槽内
  第 1 拍为延迟位（属上一词 LSB 时序位置，无信息），数据取第 2 拍起的
  ``word_bits`` 位；``lj`` 左对齐无延迟，MSB 对 WS 沿；``rj`` 右对齐，
  LSB 对槽末；
- 音频流无帧界与校验：采集尾的不完整槽按实际沿数照常解出（截断为常态，
  不标错误）；空槽（WS 翻转间无 SCK 沿）= 时钟停振 → sck-stall 告警
  （采集起始尚未起振不计）；显式 ``word_bits`` 超过槽可用位 → form 标注、
  按可用位 MSB 对齐解出（数值照常解出，ADR-004）。

解码错误是事件字段（ADR-004）：form（词宽超槽）/ sck-stall（空槽）。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import I2sEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"form", "sck-stall"})


@register
class I2sDecodeNode:
    TYPE = "i2s_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "sck": Param("str", default="", doc="位时钟 SCK/BCLK 通道名（空 = 第 1 通道）"),
        "ws": Param("str", default="", doc="字选择 WS/LRCLK 通道名（空 = 第 2 通道）"),
        "sd": Param("str", default="", doc="串行数据 SD 通道名（空 = 第 3 通道）"),
        "format": Param("enum", default="i2s", choices=("i2s", "lj", "rj"),
                        doc="对齐格式：i2s=Philips 标准（WS 领先 MSB 一拍）/"
                            "lj=左对齐/rj=右对齐"),
        "word_bits": Param("int", default=0, lo=0, hi=64,
                           doc="数据位宽（0 = 自动：i2s 取槽宽-1，lj/rj 取全槽）"),
        "ws_low_left": Param("bool", default=True,
                             doc="WS 低电平 = 左声道（部分 LJ/RJ 器件反相时取消）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        sck = params["sck"] or (names[0] if len(names) > 0 else "")
        ws = params["ws"] or (names[1] if len(names) > 1 else "")
        sd = params["sd"] or (names[2] if len(names) > 2 else "")
        for role, n in (("sck", sck), ("ws", ws), ("sd", sd)):
            if not n or n not in names:
                raise ValueError(f"{role} 通道 {n!r} 不存在；可用: {names}")
        if len({sck, ws, sd}) != 3:
            raise ValueError("SCK/WS/SD 须为三个不同通道")

        fmt = params["format"]
        wb_param = int(params["word_bits"])
        ws_low_left = bool(params["ws_low_left"])

        # 采样沿 = SCK 上升沿（I2S 接收机约定）；槽界 = WS 翻转
        sck_t, sck_lv = wave.edge_stream(sck)
        rises = [float(t) for t, lv in zip(sck_t, sck_lv) if int(lv) == 1]
        ws_t, _ = wave.edge_stream(ws)
        bounds = [float(wave.t_start)] + [float(t) for t in ws_t] + [float(wave.t_end)]

        events: list[I2sEvent] = []
        ri = 0
        seen_clock = False          # 停振 = 起振后的空槽；采集起始未起振不算
        for k in range(len(bounds) - 1):
            b0, b1 = bounds[k], bounds[k + 1]
            if b1 <= b0:            # 零宽区间（WS 沿恰落在采集尾）
                continue
            left = (wave.level_at(ws, b0) == 0) == ws_low_left
            while ri < len(rises) and rises[ri] < b0:
                ri += 1
            slot = []
            while ri < len(rises) and rises[ri] < b1:
                slot.append(rises[ri])
                ri += 1
            slot_bits = len(slot)
            if slot_bits == 0:
                if seen_clock:
                    events.append(I2sEvent("i2s.warn", b0, b1, "槽内无 SCK 沿（时钟停振）",
                                           errors=["sck-stall"], ann_class="warn"))
                continue
            seen_clock = True
            vals = [wave.level_at(sd, t) for t in slot]
            wb = wb_param or (slot_bits - 1 if fmt == "i2s" else slot_bits)
            if fmt == "i2s":
                avail = min(wb, slot_bits - 1)
                bits = vals[1:1 + avail]
            elif fmt == "lj":
                avail = min(wb, slot_bits)
                bits = vals[:avail]
            else:                                   # rj：LSB 对槽末
                avail = min(wb, slot_bits)
                bits = vals[slot_bits - avail:]
            errors: list[str] = []
            if wb > avail:
                errors.append("form")               # 词宽超槽：可用位 MSB 对齐解出
            value = 0
            for b in bits:
                value = (value << 1) | int(b)
            events.append(I2sEvent(
                "i2s.word", slot[0], slot[-1],
                f"{'L' if left else 'R'}:0x{value:X}",
                left=left, value=value, word_bits=wb, slot_bits=slot_bits,
                errors=errors,
                ann_class="err" if errors else "data"))

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
