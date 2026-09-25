"""LIN 2.x/1.x 总线被动解码器。

协议事实（LIN 1.3 / ISO 17987-2 / SAE J2602）：
- 单线总线：显性(dominant)=0、隐性(recessive)=1，空闲/帧间为隐性；字节格式与
  UART 8N1 相同：起始位(0) + 8 数据位（LSB 先行）+ 停止位(1)，无奇偶位；
- 帧结构：break（显性 ≥13 位；接收端放宽，判 break 的最短显性位数做参数
  ``break_bits``，默认 11）+ break delimiter（≥1 位隐性）+ sync 字节 0x55
  （波特率校验点）+ PID 字节（6 位帧 ID + 奇偶位 P0 = ID0⊕ID1⊕ID2⊕ID4、
  P1 = ~(ID1⊕ID3⊕ID4⊕ID5)）+ data 1–8 字节（帧内长度由上层约定，解码照实
  记录实际收到的字节数）+ checksum 字节（256 反码和）；
- checksum 模式：classic = 仅累加 data；enhanced = 从 PID 字节起累加；
  ``auto`` 按帧 ID 解析——ID 0x3C–0x3F 诊断帧用 classic，其余 enhanced
  （LIN 2.x 规则）；
- 被动帧长未知：PID 后逐字节接收，最后一个字节即 checksum、其余为 data；
  响应字节须在前一字节帧结束后 ``_RESP_SPACE_BITS``（14）位内开始，否则按帧
  尾处理（LIN 2.x 响应空间 ≤1.4 字节）；至多 9 字节封顶（8 data + checksum）。

解码错误是事件字段（ADR-004）：parity / checksum / sync / framing /
truncated。数据字节 0x00 在线上的最长显性游程为 9 位（起始位 + 8 数据零），
故 ``break_bits`` 下限 10 保证数据字节永不与 break 混淆。坏帧后重同步点 =
下一段 ≥break_bits 的显性电平（新帧头 break）。
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ....shared.waves import DigitalWave
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes
from .events import LinEvent

register_error_codes({"checksum", "sync"})

_RESP_SPACE_BITS = 14.0  # 响应字节相对前一字节帧尾的最大起始间距（位）


def pid_of(fid: int) -> int:
    """6 位帧 ID → 线上 PID 字节（P0=bit6、P1=bit7）。"""
    fid &= 0x3F
    p0 = ((fid >> 0) ^ (fid >> 1) ^ (fid >> 2) ^ (fid >> 4)) & 1
    p1 = 1 - (((fid >> 1) ^ (fid >> 3) ^ (fid >> 4) ^ (fid >> 5)) & 1)
    return fid | (p0 << 6) | (p1 << 7)


def checksum_of(pid: int, data, *, enhanced: bool) -> int:
    """256 反码和：classic 仅 data；enhanced 从 PID 字节起。"""
    s = (pid if enhanced else 0) + sum(bytes(data))
    while s > 0xFF:  # 进位回卷
        s = (s & 0xFF) + (s >> 8)
    return (~s) & 0xFF


@register
class LinDecodeNode:
    TYPE = "lin_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "lin": Param("str", default="", doc="LIN 通道名（空 = 第一个数字通道）"),
        "baud": Param("float_pos", default=19200.0, doc="位速率 Hz（sync 字节 0x55 为校验点）"),
        "checksum": Param(
            "enum", default="auto", choices=("classic", "enhanced", "auto"),
            doc="校验和模式：classic=仅 data；enhanced=从 PID 起；auto=ID 0x3C–0x3F 诊断帧 classic、其余 enhanced（LIN 2.x）",
        ),
        "break_bits": Param(
            "int", default=11, lo=10, hi=26,
            doc="break 判定的显性最短位数（规范 13，接收端放宽；下限 10 保证数据字节不与 break 混淆）",
        ),
        "invert": Param("bool", default=False, doc="电平取反（探头高电平=显性时勾选）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        ch = params["lin"] or wave.channels[0]
        if ch not in wave.channels:
            raise ValueError(f"通道 {ch!r} 不存在；可用: {list(wave.channels)}")
        bit_t = 1.0 / float(params["baud"])
        mode = params["checksum"]
        min_break = int(params["break_bits"]) * bit_t
        inv = 1 if params["invert"] else 0

        def lv(t: float) -> int:
            return wave.level_at(ch, t) ^ inv

        times, levels = wave.edge_stream(ch)
        logical = levels ^ np.uint8(inv)     # 逻辑电平（invert 覆盖探头极性）
        ft = times[logical == 0]             # 显性候选沿（跳变到显性的时刻）
        fi = np.flatnonzero(logical == 0)    # 上述沿在 times 中的下标（下一条沿必为上升）
        n = len(ft)

        def dominant_run(k: int) -> float:
            """第 k 个显性沿起的显性游程长度（无上升沿则到采集视界）。"""
            i = int(fi[k])
            rise = float(times[i + 1]) if i + 1 < len(times) else float(wave.t_end)
            return rise - float(ft[k])

        def next_fall(after: float) -> int:
            """first fall index with ft >= after（容 0.25 位抖动的提前沿）。"""
            return int(np.searchsorted(ft, after, side="left"))

        def read_byte(ts: float):
            """从起始沿 ts 锚定采样一个 8N1 字节 → (值, 停止位, 帧尾, 截断?)。

            起始位中点校验失败（伪起始）返回 None；锚定采样不重采样（ADR-005）。
            """
            if lv(ts + 0.5 * bit_t) != 0:
                return None
            val = 0
            for k in range(8):
                val |= lv(ts + (1.5 + k) * bit_t) << k
            stop = lv(ts + 9.5 * bit_t)
            return val, stop, ts + 10.0 * bit_t, ts + 9.5 * bit_t > wave.t_end

        events: list[LinEvent] = []
        k = 0
        while k < n:
            if dominant_run(k) < min_break:
                k += 1
                continue
            # ---- 帧头：break（细粒度事件，锚定 header 起点）----
            i = int(fi[k])
            tb = float(ft[k])
            t_rise = float(times[i + 1]) if i + 1 < len(times) else float(wave.t_end)
            events.append(LinEvent("lin.break", tb, t_rise, "BREAK", ann_class="start"))
            errors: list[str] = []
            if t_rise < wave.t_end and lv(t_rise + 0.5 * bit_t) != 1:
                errors.append("framing")     # delimiter 位中点非隐性

            # ---- sync 字节 0x55 ----
            k_sync = next_fall(t_rise)
            if k_sync >= n:
                events.append(LinEvent("lin.warn", tb, float(wave.t_end), "头截断",
                                       errors=["truncated"], ann_class="warn"))
                break
            b = read_byte(float(ft[k_sync]))
            if b is None or b[0] != 0x55:
                events.append(LinEvent(
                    "lin.warn", float(ft[k_sync]),
                    b[2] if b else float(ft[k_sync]) + 10.0 * bit_t,
                    f"SYNC 0x{b[0]:02X}" if b else "伪起始",
                    errors=["sync" if b else "framing"], ann_class="warn",
                ))
                k = k_sync + 1
                continue                     # 重同步：回到主循环找下一个 break
            _, stop_s, t_end_s, trunc_s = b
            if stop_s != 1:
                errors.append("framing")
            if trunc_s:
                errors.append("truncated")

            # ---- PID 字节 ----
            k_pid = next_fall(t_end_s - 0.25 * bit_t)
            if k_pid >= n:
                events.append(LinEvent("lin.warn", tb, t_end_s, "PID 截断",
                                       errors=errors + ["truncated"], ann_class="warn"))
                break
            b = read_byte(float(ft[k_pid]))
            if b is None:
                events.append(LinEvent("lin.warn", tb, t_end_s, "伪起始",
                                       errors=errors + ["framing"], ann_class="warn"))
                k = k_pid + 1
                continue
            pid_raw, stop_p, t_end_p, trunc_p = b
            fid = pid_raw & 0x3F
            p0 = ((fid >> 0) ^ (fid >> 1) ^ (fid >> 2) ^ (fid >> 4)) & 1
            p1 = 1 - (((fid >> 1) ^ (fid >> 3) ^ (fid >> 4) ^ (fid >> 5)) & 1)
            parity_ok = ((pid_raw >> 6) & 1) == p0 and ((pid_raw >> 7) & 1) == p1
            if not parity_ok:
                errors.append("parity")
            if stop_p != 1:
                errors.append("framing")
            if trunc_p:
                errors.append("truncated")
            enhanced = (mode == "enhanced") or (
                mode == "auto" and not (0x3C <= fid <= 0x3F))

            # ---- data + checksum：逐字节接收（按时间重锚），最后一字节即 checksum ----
            got: list[tuple[int, bool]] = []
            t_end_frame = t_end_p
            k_cur = next_fall(t_end_p - 0.25 * bit_t)
            while len(got) < 9:
                if k_cur >= n:
                    break
                tn = float(ft[k_cur])
                if tn > t_end_frame + _RESP_SPACE_BITS * bit_t:
                    break                    # 响应空间超限 → 帧尾
                if dominant_run(k_cur) >= min_break:
                    break                    # 下一帧头 break → 帧尾
                b = read_byte(tn)
                if b is None:
                    k_cur += 1
                    continue                 # 伪起始毛刺：跳过继续找
                val, stop_d, t_end_d, trunc_d = b
                got.append((val, trunc_d))
                if stop_d != 1:
                    errors.append("framing")
                t_end_frame = t_end_d
                k_cur = next_fall(t_end_d - 0.25 * bit_t)

            if len(got) >= 2:
                data = bytes(v for v, _ in got[:-1])
                ck_recv, trunc_ck = got[-1]
            else:
                # <2 字节无法区分 data/checksum：按截断帧诚实标注
                data = b""
                ck_recv, trunc_ck = got[0] if got else (-1, True)
                errors.append("truncated")

            if ck_recv == -1 or trunc_ck:
                checksum_ok = False
                if trunc_ck and "truncated" not in errors:
                    errors.append("truncated")
            else:
                expected = checksum_of(pid_raw, data, enhanced=enhanced)
                checksum_ok = expected == ck_recv
                if not checksum_ok:
                    errors.append("checksum")

            label = f"0x{fid:02X} [{len(data)}]"
            if data:
                label += " " + " ".join(f"{x:02X}" for x in data)
            events.append(LinEvent(
                "lin.frame", tb, t_end_frame, label, errors=errors,
                ann_class=("err" if errors else "data"),
                pid=pid_raw, id=fid, parity_ok=parity_ok, data=data,
                checksum=ck_recv, checksum_ok=checksum_ok, enhanced=enhanced,
            ))
            k = k_cur                        # 恢复点：下一段 ≥break 阈值的显性电平
        return {"out": events}
