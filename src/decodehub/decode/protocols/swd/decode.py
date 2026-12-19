"""ARM SWD（Serial Wire Debug）两线被动解码器。

协议事实（ARM IHI0031 ADIv5 §4.4 / B4.2.2；ADIv6 包格式相同）：
- 两线：SWCLK（host 驱动时钟）、SWDIO（双向数据，LSB 先行）；
- 发送方在 SWCLK 下降沿驱动 SWDIO，接收方在上升沿采样（``sample_edge`` 可反选）；
- 偶校验约定（IHI0031 B4.2.2："If the number of bits set to 1 is odd, then the
  parity bit is set to 1"）：被校验位 1 的个数为奇 → 奇偶位=1，偶 → 0，即含
  奇偶位后总 1 数为**偶**；
- 包结构：8 位请求 [start=1, APnDP, RnW, A2, A3, P(偶), stop=0, park=1]
  → 1 turnaround → 3 位 ACK（OK=001 / WAIT=010 / FAULT=100，LSB 先行）
  → ACK=OK 时：读 = 33 位（数据 + 偶校验）+ 1 turnaround；
  写 = 1 turnaround + 33 位（数据 + 偶校验）；
- line reset：SWDIO 连续 >50 时钟高（≥51；``swd.reset`` 事件；被打断的半包
  静默丢弃）；
- JTAG→SWD 附着序列（IHI0031 B4.3.3）：>50 时钟高（TAP 复位）后紧跟 16 位魔数
  0xE79E（MSB 先行）→ ``swd.jtag_to_swd`` 事件，魔数位流不进 SWD 状态机；
  无 >50 高游程前导的裸魔数属 spec 外位流，仍按 req-framing 告警。

解码错误是事件字段（ADR-004）：req-parity / data-parity / wait / fault /
ack-invalid / req-framing / truncated。解码永不中断，恢复点 = 下一包起始位。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import SwdEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({
    "req-parity", "data-parity", "ack-invalid", "req-framing", "wait", "fault",
})

_ACK_NAMES = {0b001: "ok", 0b010: "wait", 0b100: "fault"}
# JTAG→SWD 魔数（IHI0031 B4.3.3，线序 MSB 先行）；阈值命中点向前窥探的采样点数
# （覆盖 TAP 复位拖长到 ~80 时钟后仍紧跟魔数的实现）
_JTAG_TO_SWD = 0xE79E
_SEQ_PEEK_BITS = 48


def _peek_jtag_seq(wave: DigitalWave, dio: str, sample_times, i: int) -> int:
    """line reset 阈值命中点（采样点 i）向前窥探：后续 48 个采样点内是否出现
    JTAG→SWD 魔数。命中返回魔数首位相对当前点的偏移（≥1），否则 0。

    spec 要求魔数前必有 >50 TMS 高时钟，因此在阈值命中点窥探——既有协议依据，
    又天然排除普通报文位流撞上魔数的误报（真请求 stop=0，与魔数 b6=1 必然分叉）。
    """
    window = [wave.level_at(dio, float(sample_times[k]))
              for k in range(i + 1, min(i + 1 + _SEQ_PEEK_BITS, len(sample_times)))]
    for j in range(len(window) - 15):
        v = 0
        for b in window[j : j + 16]:      # 首采样位为 MSB（线序）
            v = (v << 1) | b
        if v == _JTAG_TO_SWD:
            return j + 1
    return 0


@register
class SwdDecodeNode:
    TYPE = "swd_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "clk": Param("str", default="", doc="SWCLK 通道名（空 = 第 1 通道）"),
        "dio": Param("str", default="", doc="SWDIO 通道名（空 = 第 2 通道）"),
        "sample_edge": Param("enum", default="rising", choices=("rising", "falling"),
                             doc="SWDIO 采样时钟沿（标准为上升沿）"),
        "reset_clocks": Param("int", default=51, lo=2, hi=1000000,
                              doc="SWDIO 连续高 ≥N 时钟判为 line reset"
                                  "（spec 要求 >50 个时钟，即 ≥51；默认 51 贴合规格）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        clk = params["clk"] or (names[0] if names else "")
        dio = params["dio"] or (names[1] if len(names) > 1 else "")
        for n in (clk, dio):
            if n and n not in names:
                raise ValueError(f"通道 {n!r} 不存在；可用: {names}")
        if not clk or not dio:
            raise ValueError("缺少 SWDIO 通道；SWD 需要 SWCLK + SWDIO 两个数字通道")
        if dio == clk:
            raise ValueError(f"SWCLK 与 SWDIO 不能是同一通道 {clk!r}")

        target = 1 if params["sample_edge"] == "rising" else 0
        clk_t, clk_lv = wave.edge_stream(clk)
        sample_times = clk_t[clk_lv == target]
        thr = int(params["reset_clocks"])

        events: list[SwdEvent] = []
        # 连续高时钟游程（全状态计数）：≥thr → line reset，每游程只报一次
        high_run, run_t0, reset_emitted = 0, 0.0, False
        # 请求锚定每高游程至多一次：游程中途不再重复取 8 位窗口，避免复位
        # 游程尾部与后续包位流粘连错位（低电平即清除，正常包间游程天然断开）
        run_anchored = False
        # JTAG→SWD 魔数位流剩余跳过数：这些采样点不进 SWD 状态机（防伪请求告警）
        suppress = 0
        last_t = wave.t_start

        IDLE, REQ, TURN, ACK, DATA = range(5)
        state, turn_next = IDLE, IDLE
        buf = nbits = 0
        pkt_t0 = 0.0
        req: dict | None = None
        ack_val = ack_n = 0
        data_val = dn = 0

        for i, st in enumerate(sample_times):
            t = float(st)
            last_t = t
            bit = wave.level_at(dio, t)

            if bit:
                if high_run == 0:
                    run_t0 = t
                high_run += 1
                if high_run == thr and not reset_emitted:
                    events.append(SwdEvent(
                        "swd.reset", run_t0, t,
                        f"总线复位（SWDIO 连续高 ≥{thr} 时钟）",
                        clocks=high_run, ann_class="warn"))
                    reset_emitted = True
                    run_anchored = True
                    state, req = IDLE, None  # 复位打断的半包静默丢弃
                    seq_off = _peek_jtag_seq(wave, dio, sample_times, i)
                    if seq_off:              # 魔数紧跟（含 TAP 填充高位）→ 序列事件
                        events.append(SwdEvent(
                            "swd.jtag_to_swd",
                            float(sample_times[i + seq_off]),
                            float(sample_times[i + seq_off + 15]),
                            "JTAG→SWD 切换序列（0xE79E）", ann_class="warn"))
                        suppress = seq_off + 16
            else:
                high_run = 0
                reset_emitted = False
                run_anchored = False

            if suppress > 0:             # 魔数位流：高游程照常计数，状态机跳过
                suppress -= 1
                continue
            if state == TURN:            # 方向切换时钟，值不采样
                state = turn_next
            elif state == IDLE:
                if bit and not run_anchored:
                    state, buf, nbits = REQ, 1, 1
                    pkt_t0 = t
                    run_anchored = True
            elif state == REQ:
                buf |= bit << nbits
                nbits += 1
                if nbits == 8:
                    if (buf >> 6) & 1 != 0 or (buf >> 7) & 1 != 1:
                        # 全 1 窗口（stop 恒 0 的真请求不可能）= 未达阈值的高游程
                        # （短复位/JTAG-SWD 序列前缀）：静默重同步，不刷告警
                        if buf != 0xFF:
                            events.append(SwdEvent(
                                "swd.warn", pkt_t0, t,
                                f"请求帧不合法（0b{buf:08b}）",
                                errors=["req-framing"], ann_class="warn"))
                        state = IDLE    # 重同步：从下个高电平位重新找起始位
                    else:
                        apndp, rnw = (buf >> 1) & 1, (buf >> 2) & 1
                        a2, a3, p = (buf >> 3) & 1, (buf >> 4) & 1, (buf >> 5) & 1
                        # 偶校验（IHI0031 B4.2.2）：含校验位 P 后总 1 数为偶才合法
                        even = (apndp + rnw + a2 + a3 + p) % 2 == 0
                        req = {"apndp": apndp, "rnw": rnw,
                               "addr": (a3 << 1 | a2) << 2,
                               "errors": [] if even else ["req-parity"]}
                        state, turn_next = TURN, ACK
                        ack_val = ack_n = 0
            elif state == ACK:
                ack_val |= bit << ack_n
                ack_n += 1
                if ack_n == 3:
                    name = _ACK_NAMES.get(ack_val)
                    if name == "ok":
                        data_val = dn = 0
                        if req["rnw"]:   # 读：目标继续驱动数据，无 turnaround
                            state = DATA
                        else:            # 写：先 turnaround 换 host 驱动
                            state, turn_next = TURN, DATA
                    elif name:
                        errors = list(req["errors"]) + [name]
                        events.append(_transfer(req, name, None, pkt_t0, t, errors))
                        state = IDLE
                    else:
                        errors = list(req["errors"]) + ["ack-invalid"]
                        events.append(SwdEvent(
                            "swd.transfer", pkt_t0, t,
                            f"{_base(req)} [ACK={ack_val:03b}]", errors=errors,
                            ann_class="err", ack="bad",
                            apndp=req["apndp"], rnw=req["rnw"], addr=req["addr"]))
                        state = IDLE
            else:  # DATA：32 位数据（LSB 先行）+ 1 位偶校验
                if dn < 32:
                    data_val |= bit << dn
                    dn += 1
                else:
                    errors = list(req["errors"])
                    if (bin(data_val).count("1") + bit) % 2 != 0:
                        errors.append("data-parity")
                    events.append(_transfer(req, "ok", data_val, pkt_t0, t, errors))
                    if req["rnw"]:       # 读包以 turnaround 收尾；写包即止
                        state, turn_next = TURN, IDLE
                    else:
                        state = IDLE

        # 采集结束仍有半包 → truncated 事件（ADR-004：缺陷是字段不是异常）
        if state == REQ and nbits:
            events.append(SwdEvent(
                "swd.warn", pkt_t0, last_t, f"请求截断（{nbits}/8 位）",
                errors=["truncated"], ann_class="warn"))
        elif req is not None and (state in (ACK, DATA)
                                  or (state == TURN and turn_next == DATA)):
            ack = "" if state in (ACK, TURN) else "ok"
            events.append(_transfer(req, ack, None, pkt_t0, last_t,
                                    list(req["errors"]) + ["truncated"]))

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}


def _base(req: dict) -> str:
    return (f"{'AP' if req['apndp'] else 'DP'} "
            f"{'R' if req['rnw'] else 'W'} 0x{req['addr']:X}")


def _transfer(req: dict, ack: str, data: int | None,
              t0: float, t1: float, errors: list[str]) -> SwdEvent:
    if ack == "ok" and data is not None:
        label = f"{_base(req)} = 0x{data:08X}"
    elif ack == "ok":
        label = f"{_base(req)} [截断]"
    elif ack == "":
        label = f"{_base(req)} [无应答]"
    else:
        label = f"{_base(req)} [{ack.upper()}]"
    return SwdEvent("swd.transfer", t0, t1, label, errors=errors,
                    ann_class="data" if not errors else "err",
                    apndp=req["apndp"], rnw=req["rnw"], addr=req["addr"],
                    ack=ack, data=data)
