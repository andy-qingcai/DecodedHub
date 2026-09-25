"""IEEE 802.3 MDIO（SMI 管理接口）双线被动解码器。

协议事实（IEEE 802.3 Clause 22 / Clause 45，SMI）：
- 两线：MDC（station 管理 entity 驱动的时钟）+ MDIO（双向数据，MSB 先行）；
  MDIO 在 MDC **上升沿**被采样（沿间电平不变；MDC 占空比不假设——解码只看
  上升沿序列，ADR-005 跳变驱动、不重采样）；
- 帧结构：preamble（spec 32×1，可缺省）→ ST[1:0] → OP[1:0] → 地址 10 位 →
  TA[1:0] → DATA[15:0]，全部 MSB 先行；
- Clause 22：ST=01；OP：01=写 / 10=读；地址 = PHYAD[4:0]+REGAD[4:0]；写帧
  TA 两位由主机继续驱动（规范值 10），读帧 TA 为两周期 turn-around 后由
  从机驱动数据；
- Clause 45：ST=00；OP：00=address（写 DEVAD 寄存器指针）/ 01=写 / 11=读 /
  10=postread（读后地址自增，读类帧）；地址 = PRTAD[4:0]+DEVAD[4:0]；
  address/写帧 TA 同为主机驱动 10，读类帧 TA 为两周期 Z；address 帧后跟同
  DEVAD 的数据帧——被动端只看到两个独立帧，各自成事件；
- 三态简化（README 信号模型）：数字采集里 Z 呈上拉后的 1 或悬空；解码对读
  类帧的 TA 两个采样点只跳过不取值（按「读方向翻转点」推断），主机驱动的
  TA 校验规范值 10，不合法记 ``ta`` 错误字段。

解码错误是事件字段（ADR-004）：st / op / ta / truncated。解码永不中断；
恢复点 = 回到帧头搜寻：候选 preamble（≥``min_preamble_bits`` 个连续 1）后的
首个 0 即 ST 首位（两种 clause 的 ST 首位恒 0），auto 模式下亦即下一个合法
ST 序列 01/00；强制 clause 模式下另一种 ST 记 ``st`` 错误后同样重新同步。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import MdioEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"st", "op", "ta"})

_C45_OPS = {0b00: "address", 0b01: "write", 0b11: "read", 0b10: "postread"}
_C22_OPS = {0b01: "write", 0b10: "read"}
_OP_CN = {"address": "ADDR", "write": "W", "read": "R", "postread": "R+"}


@register
class MdioDecodeNode:
    TYPE = "mdio_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "mdc": Param("str", default="", doc="MDC 时钟通道名（空 = 第 1 通道）"),
        "mdio": Param("str", default="", doc="MDIO 数据通道名（空 = 第 2 通道）"),
        "min_preamble_bits": Param("int", default=1, lo=0, hi=4096,
                                   doc="帧头要求 ST 首位 0 之前至少 N 个连续 1 的 "
                                       "preamble（0 = 容忍无 preamble，任意 0 位皆候选帧头）"),
        "clause": Param("enum", default="auto", choices=("c22", "c45", "auto"),
                        doc="帧格式：auto 按 ST 位区分（01→CL22 / 00→CL45）；"
                            "强制 c22/c45 时另一种 ST 记 st 错误并重新同步"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        mdc = params["mdc"] or (names[0] if names else "")
        mdio = params["mdio"] or (names[1] if len(names) > 1 else "")
        for n in (mdc, mdio):
            if n and n not in names:
                raise ValueError(f"通道 {n!r} 不存在；可用: {names}")
        if not mdc or not mdio:
            raise ValueError("缺少 MDIO 通道；MDIO 需要 MDC + MDIO 两个数字通道")
        if mdc == mdio:
            raise ValueError(f"MDC 与 MDIO 不能是同一通道 {mdc!r}")

        min_pre = int(params["min_preamble_bits"])
        forced = params["clause"]  # "c22" | "c45" | "auto"

        clk_t, clk_lv = wave.edge_stream(mdc)
        rising = clk_t[clk_lv == 1]          # MDIO 只在 MDC 上升沿被采样
        events: list[MdioEvent] = []
        last_t = wave.t_start

        HUNT, ST, OP, ADDR, TA, DATA = range(6)
        state = HUNT
        ones_run, run_t0 = 0, 0.0            # 候选 preamble：连续 1 游程
        frame_t0 = cand_t0 = 0.0             # 帧起点（含 preamble）/ ST 首位时刻
        pre_len = 0
        cl = op = ""
        buf = n = 0
        a1 = a2 = 0                          # PHYAD/PRTAD、REGAD/DEVAD
        host_ta = ta_n = ta_val = 0
        ta_repr = ""
        data_val = dn = 0

        def _transfer(t_end: float, truncated: bool = False) -> None:
            errors: list[str] = []
            if host_ta and ta_repr and ta_repr != "10":
                errors.append("ta")
            if truncated:
                errors.append("truncated")
            if cl == "c22":
                head = f"{_OP_CN[op]} PHY {a1:02X} REG {a2:02X}"
                fields = {"phyad": a1, "regad": a2, "prtad": None, "devad": None}
            else:
                head = f"{_OP_CN[op]} PRT {a1:02X} DEV {a2:02X}"
                fields = {"phyad": None, "regad": None, "prtad": a1, "devad": a2}
            done = not truncated
            label = (f"{head} = 0x{data_val:04X}" if done
                     else f"{head} [截断 {'/'.join(errors)}]")
            events.append(MdioEvent(
                "mdio.transfer", frame_t0, t_end, label, errors=errors,
                ann_class="data" if not errors else "err",
                clause=cl, op=op, ta=ta_repr if (done or ta_repr) else "",
                preamble_len=pre_len,
                data=data_val if done else None, **fields))

        def _warn(t0: float, t1: float, msg: str, code: str) -> None:
            events.append(MdioEvent("mdio.warn", t0, t1, msg,
                                    errors=[code], ann_class="warn"))

        for st in rising:
            t = float(st)
            last_t = t
            bit = wave.level_at(mdio, t)

            if state == HUNT:
                if bit:
                    if ones_run == 0:
                        run_t0 = t
                    ones_run += 1
                elif ones_run >= min_pre:
                    # 本 0 = ST 首位（两种 clause 的 ST 首位恒 0）
                    state = ST
                    cand_t0 = t
                    frame_t0 = run_t0 if ones_run else t
                    pre_len = ones_run
                    ones_run = 0
                else:
                    ones_run = 0        # 无候选资格的孤立 0：游程清零
            elif state == ST:
                if forced == "c22":
                    cl, ok = "c22", bit == 1
                elif forced == "c45":
                    cl, ok = "c45", bit == 0
                else:
                    cl, ok = ("c22" if bit else "c45"), True
                if ok:
                    state, buf, n = OP, 0, 0
                else:
                    _warn(cand_t0, t,
                          f"ST 位不合法（CL22=01 / CL45=00，采到 0b0{bit}）", "st")
                    state = HUNT          # 重同步：下一候选 preamble / ST 序列
            elif state == OP:
                buf = (buf << 1) | bit
                n += 1
                if n == 2:
                    op = (_C22_OPS if cl == "c22" else _C45_OPS).get(buf, "")
                    if op:
                        state, a1, a2, n = ADDR, 0, 0, 0
                    else:
                        _warn(frame_t0, t,
                              f"OP 不合法（CL22 仅 01=写/10=读，采到 0b{buf:02b}）",
                              "op")
                        state = HUNT      # 候选帧头是假 ST / OP 受损 → 重新同步
            elif state == ADDR:
                if n < 5:
                    a1 = (a1 << 1) | bit
                else:
                    a2 = (a2 << 1) | bit
                n += 1
                if n == 10:
                    host_ta = op in ("write", "address")   # 读类帧 TA 为 Z
                    state, ta_n, ta_val, ta_repr = TA, 0, 0, ""
            elif state == TA:
                if host_ta:
                    ta_val = (ta_val << 1) | bit
                    ta_n += 1
                    if ta_n == 2:
                        ta_repr = f"{ta_val:02b}"
                        state, data_val, dn = DATA, 0, 0
                else:
                    ta_n += 1            # 读 turn-around：Z 两周期，值不采样
                    if ta_n == 2:
                        ta_repr = "z"
                        state, data_val, dn = DATA, 0, 0
            else:  # DATA：16 位 MSB 先行
                data_val = (data_val << 1) | bit
                dn += 1
                if dn == 16:
                    _transfer(t)         # t_end = 最后一个数据位采样时刻
                    state = HUNT
                    ones_run = 0

        # 采集结束仍有半帧 → truncated 事件（ADR-004：缺陷是字段不是异常）
        if state == ST:
            _warn(cand_t0, last_t, "帧在 ST 相截断", "truncated")
        elif state == OP:
            _warn(frame_t0, last_t, f"帧在 OP 相截断（{n}/2 位）", "truncated")
        elif state in (ADDR, TA, DATA):
            _transfer(last_t, truncated=True)

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
