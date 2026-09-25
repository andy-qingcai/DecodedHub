"""ARINC 429 被动解码器（差分双极性 RZ 三态，32 位定长字，gap 定界）。

协议事实（ARINC 429 惯例）：
- 物理层：差分双极性 RZ 三态。a_pos/a_neg 两根数字线还原三态——同相
  (pos=1, neg=0) = 1、反相 (0,1) = 0、双低 (0,0) = NULL；每位**前半**打一个
  极性脉冲（1=HI / 0=LO），**后半恒 NULL**，因此字内每一位都自带一颗脉冲，
  位流自时钟（脉冲即采样事件，ADR-005 意义下无需任何重采样）；
- (1,1) 双高为物理非法态（探头/接线错误）→ ``invalid-level`` 告警，按 NULL
  对待、解码不中断；
- 速率 100 kbps / 12.5 kbps 两档。``speed="auto"``：相邻脉冲间隔的最小值
  聚类仲裁位周期（字间隔 ≥ min_gap_bits 不会污染最小簇）；若大量间隔聚在
  8×T（12.5k 字混入 100k 流的特征）→ ``speed-mixed`` 告警。单采集混两档
  时 gap 与位周期在数学上不可分（100k 的 7 位 gap ≡ 12.5k 的连续位间隔），
  本解码器按较快档解码并诚实告警（README 声明该假设）；
- **gap 定界**（本协议无同步字）：字间隔 ≥ ``min_gap_bits``（缺省 4）位时间
  即字边界（半位容差）；字内必须连续 32 位——字内脉冲间隔偏离位周期栅格
  或出现位元缺失 → ``gap_violation``（缺失位元按 0 补位、诚实标注，不中断）；
  不足 32 位遇字边界或采集尾 → ``truncated``；字已满 32 位而下一脉冲不构成
  边界（间隔 < min_gap_bits，超规范连续发送）→ 字照常发出 + 间隔不足
  ``gap_violation`` 告警事件，下一字从该脉冲起照常解出；
- 字段（线上位序 = 字位 1 先行）：label = 字位 1–8，**MSB 先行**（与其余
  字段相反，解码端反转后按 429 惯例八进制呈现）；SDI = 字位 9–10、data =
  字位 11–29（原始 19 位）、SSM = 字位 30–31，均 LSB 先行；P = 字位 32，
  **奇校验**（全字 1 的个数为奇）→ 不符 ``errors=["parity"]``；truncated 字
  校验未完成 → ``parity_ok=False``（can.frame 的 crc_ok 先例）。

解码错误是事件字段（ADR-004）：parity / gap_violation / truncated /
speed-mixed / invalid-level。信号级缺陷不中断解码：字的恢复点 = 下一字边界
（gap ≥ min_gap_bits），总线级恢复点 = 线对回到合法三态。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import A429Event
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"gap_violation", "speed-mixed", "invalid-level"})

_SPEEDS_HZ = {"100k": 100000.0, "12.5k": 12500.0}


def _label_id_of(bits: list[int]) -> int:
    """label（字位 1–8）：线上 MSB 先行 → 反转拼值（字位 1 = label 最高位）。"""
    v = 0
    for b in bits[:8]:
        v = (v << 1) | b
    return v


def _lsb_val(bits: list[int], lo: int, hi: int) -> int:
    """线上 LSB 先行字段 [lo, hi) → 整数（首个传输位 = 最低有效位）。"""
    v = 0
    for k, b in enumerate(bits[lo:hi]):
        v |= (b & 1) << k
    return v


def _fmt_note(fmt: str, data: int) -> str:
    """``fmt`` 参数只影响呈现注释（不改变 data 的原始 19 位数值）。"""
    if fmt == "bnr":
        sign = (data >> 18) & 1
        mag = data - (1 << 19) if sign else data   # 19 位二进制补码（BNR 惯例）
        return f"(BNR {'-' if sign else '+'}{abs(mag)})"
    if fmt == "bcd":
        # BCD 字按 4 位一组自低位起读（bit29 作符号位时最高组可能不足 4 位）
        digits = []
        for k in range(5):
            nib = (data >> (4 * k)) & 0xF
            digits.append(str(nib) if nib < 10 else f"{nib:X}")
        return "(BCD " + ".".join(reversed(digits)) + ")"
    return f"(RAW 0x{data:05X})"


def _word_label(label_id: int, sdi: int, data: int, ssm: int, fmt: str) -> str:
    return (f"{label_id:o}o SDI={sdi} SSM={ssm:02b} "
            f"D=0x{data:05X} {_fmt_note(fmt, data)}")


def _tri_state_segments(wave: DigitalWave, pos: str, neg: str) -> list[tuple[float, str]]:
    """两线电平 → 三态段流 [(t, "pn")]（p/n ∈ {0,1}，"11" 为非法态）。

    跳变驱动：只在任一线跳变处推进状态，不重采样（ADR-005）。
    """
    pt, pl = wave.edge_stream(pos)
    nt, nl = wave.edge_stream(neg)
    p_lvl = (wave.initial >> wave.bit_index(pos)) & 1
    n_lvl = (wave.initial >> wave.bit_index(neg)) & 1
    segs: list[tuple[float, str]] = []
    if f"{p_lvl}{n_lvl}" != "00":                  # 起始非 NULL（含非法态）如实记录
        segs.append((wave.t_start, f"{p_lvl}{n_lvl}"))
    ip = in_ = 0
    while ip < len(pt) or in_ < len(nt):
        if in_ >= len(nt) or (ip < len(pt) and pt[ip] < nt[in_]):
            t, p_lvl = float(pt[ip]), int(pl[ip])
            ip += 1
        elif ip >= len(pt) or nt[in_] < pt[ip]:
            t, n_lvl = float(nt[in_]), int(nl[in_])
            in_ += 1
        else:                       # 两线同一时刻跳变：原子迁移，无中间幻影态
            t = float(pt[ip])
            p_lvl, n_lvl = int(pl[ip]), int(nl[in_])
            ip += 1
            in_ += 1
        segs.append((t, f"{p_lvl}{n_lvl}"))
    return segs


def _pulses_and_invalid(segs: list[tuple[float, str]], t_end: float):
    """三态段流 → (脉冲 [(起点, 位值)], 非法态游程 [(t0, t1)])。

    脉冲 = 进入 HI("10")/LO("01") 态，止于回到 NULL/非法；"11" 双高按 NULL
    对待并记非法游程（解码不中断，ADR-004）。
    """
    pulses: list[tuple[float, int]] = []
    invalid: list[tuple[float, float]] = []
    inv_t0: float | None = None
    cur: tuple[float, int] | None = None
    for i, (t, st) in enumerate(segs):
        if i + 1 < len(segs) and segs[i + 1][0] == t:
            continue                # 零时长中间态（不存在的电平，防御真实采集量化）
        if st == "11":
            if cur is not None:
                pulses.append(cur)
                cur = None
            if inv_t0 is None:
                inv_t0 = t
            continue
        if inv_t0 is not None:
            invalid.append((inv_t0, t))
            inv_t0 = None
        if st == "00":
            if cur is not None:
                pulses.append(cur)
                cur = None
        else:                          # "10"=1 / "01"=0：新脉冲起点（RZ 保证脉冲间必有 NULL）
            cur = (t, 1 if st == "10" else 0)
    if inv_t0 is not None:
        invalid.append((inv_t0, t_end))
    if cur is not None:
        pulses.append(cur)
    return pulses, invalid


def _estimate_bit_t(intervals: list[float]) -> tuple[float, list[float]]:
    """auto：最小脉冲间隔聚类仲裁位周期；返回 (T, 慢速簇间隔)。

    慢速簇 = 落在 8×T ±3% 的间隔（12.5k 连续位特征）；≥3 个判为两档混杂
    （与 100k 的 7 位 gap 数学不可分，诚实告警、按较快档解码）。
    """
    m = min(intervals)
    cands = [w for w in intervals if w <= 1.5 * m]
    t_bit = float(sorted(cands)[len(cands) // 2]) if cands else m
    slow = [w for w in intervals if abs(w / t_bit - 8.0) <= 0.24]
    return t_bit, slow


@register
class A429DecodeNode:
    TYPE = "a429_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "apos": Param("str", default="", doc="A429 A 线通道名（同相 = 1；空 = 第 1 通道）"),
        "aneg": Param("str", default="", doc="A429 B 线通道名（反相 = 0；空 = 第 2 通道）"),
        "speed": Param("enum", default="auto", choices=("auto", "100k", "12.5k"),
                       doc="位速率：auto=脉冲间隔聚类仲裁（混两档发告警、按较快档解码）"
                           "/100k/12.5k"),
        "min_gap_bits": Param("int", default=4, lo=1, hi=16,
                              doc="字定界 gap 阈值（位时间）：字间隔 ≥ min_gap_bits 即字边界"),
        "fmt": Param("enum", default="bnr", choices=("bnr", "bcd", "raw"),
                     doc="data 呈现注释：bnr（19 位补码 ±幅值）/bcd（4 位一组）/raw（十六进制）；"
                         "只影响事件 label 注释，不改变 data 数值"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        apos = params["apos"] or (names[0] if names else "")
        aneg = params["aneg"] or (names[1] if len(names) > 1 else "")
        for role, n in (("apos", apos), ("aneg", aneg)):
            if not n or n not in names:
                raise ValueError(f"{role} 通道 {n!r} 不存在；可用: {names}")
        if apos == aneg:
            raise ValueError(f"apos/aneg 须为两个不同通道；得到 {apos!r} 双写")

        min_gap = int(params["min_gap_bits"])
        fmt = params["fmt"]
        segs = _tri_state_segments(wave, apos, aneg)
        pulses, invalid_runs = _pulses_and_invalid(segs, float(wave.t_end))

        events: list[A429Event] = []
        for t0, t1 in invalid_runs:
            events.append(A429Event(
                "a429.warn", t0, t1, "线对双高（非法电平态）", errors=["invalid-level"],
                ann_class="warn"))
        if not pulses:
            if not events:
                raise ValueError("无 A429 脉冲活动（两线恒 NULL）")
            events.sort(key=lambda e: (e.t_start, e.t_end))
            return {"out": events}

        intervals = [b[0] - a[0] for a, b in zip(pulses, pulses[1:])]
        if params["speed"] == "auto":
            if not intervals:
                raise ValueError("自动速率仲裁失败: 仅 1 颗脉冲")
            t_bit, slow = _estimate_bit_t(intervals)
            if len(slow) >= 3:
                k = intervals.index(slow[0])
                events.append(A429Event(
                    "a429.warn", pulses[k][0], pulses[k + 1][0],
                    f"检测到两种位速率活动（约 {1 / t_bit:.0f} 与 {1 / t_bit / 8:.0f} bps 混杂）；"
                    "按较快档解码，慢速档位将误判为字边界",
                    errors=["speed-mixed"], ann_class="warn"))
        else:
            t_bit = 1.0 / _SPEEDS_HZ[params["speed"]]

        # ---- 字循环：gap 定界 + 脉冲自时钟逐位收集（锚定推进，ADR-005）----
        # 状态：bits=线上位序收集（下标 0 = 字位 1）；t_word=字首脉冲；gap_bad=
        # 字内 gap 纪律破坏；pad_filled=上一字以补位方式填满（抑制字间告警）。
        state: dict = {}
        prev_t: float | None = None

        def emit_word(truncated: bool) -> None:
            """满字/遇界的字 → a429.word 事件（错误是字段，ADR-004）。"""
            bits = state["bits"]
            errors: list[str] = []
            if state["gap_bad"]:
                errors.append("gap_violation")
            if truncated:
                errors.append("truncated")
            w = (bits + [0] * 32)[:32]              # 截尾/补位按 0 补齐 32 位解析
            if truncated:
                parity_ok = False                   # 校验未完成（can.crc_ok 先例）
            else:
                parity_ok = sum(w) % 2 == 1
                if not parity_ok:
                    errors.append("parity")
            label_id = _label_id_of(w)
            sdi = _lsb_val(w, 8, 10)
            data = _lsb_val(w, 10, 29)
            ssm = _lsb_val(w, 29, 31)
            events.append(A429Event(
                "a429.word", state["t_word"], prev_t + t_bit,
                _word_label(label_id, sdi, data, ssm, fmt),
                errors=errors, ann_class="err" if errors else "data",
                label_id=label_id, sdi=sdi, data=data, ssm=ssm,
                parity_ok=parity_ok))

        for tp, v in pulses:
            if prev_t is None:                      # 首脉冲：起字
                state = {"bits": [v], "t_word": tp, "gap_bad": False, "pad_filled": False}
            else:
                interval = tp - prev_t
                gap_bits = interval / t_bit - 1.0
                if gap_bits >= min_gap - 0.5:       # 字边界（半位容差）
                    emit_word(truncated=len(state["bits"]) < 32)
                    state = {"bits": [v], "t_word": tp, "gap_bad": False,
                             "pad_filled": False}
                elif len(state["bits"]) >= 32:      # 已满 32 位但下一脉冲不构成边界
                    emit_word(truncated=False)
                    if not state["pad_filled"]:     # 补位填满的字已带 gap_violation
                        events.append(A429Event(
                            "a429.warn", prev_t + t_bit, tp,
                            f"字间隔 {gap_bits:.1f} 位 < min_gap_bits={min_gap}"
                            "（超规范连续发送）",
                            errors=["gap_violation"], ann_class="warn"))
                    state = {"bits": [v], "t_word": tp, "gap_bad": False,
                             "pad_filled": False}
                else:                               # 字内推进
                    n = max(1, int(round(interval / t_bit)))
                    bad = n > 1 or abs(interval - n * t_bit) > 0.5 * t_bit
                    state["gap_bad"] = state["gap_bad"] or bad
                    state["bits"].extend([0] * (n - 1))   # 缺失位元按 0 补位（诚实标注）
                    state["bits"].append(v)
                    del state["bits"][32:]                # 补位只到 32（字已 gap_bad）
                    state["pad_filled"] = bad and len(state["bits"]) >= 32
            prev_t = tp
        if state:
            emit_word(truncated=len(state["bits"]) < 32)   # 采集尾收字

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
