"""CAN 2.0A/2.0B + CAN FD 被动解码器。

协议事实（ISO 11898-1 / Bosch CAN 2.0B；FD 按 ISO 11898-1:2015）：
- 差分总线取单端位流：显性(dominant)=0、隐性(recessive)=1，空闲/帧间为隐性；
  ``invert`` 覆盖探头极性（CAN_H 阈值取样常见高电平=显性）；
- 异步 NRZ 无时钟线：每个 隐→显 沿做**硬同步**（真接收机语义，含 ACK 槽与
  帧内填充位），在 ``sample_point``（缺省 75%）处采样——填充域内同步点间隔
  ≤6 位（填充规则保证），发端钟差被逐段吸收；
- 经典帧结构（MSB 先行）：SOF + 仲裁（11 位 ID + RTR，扩展帧在 SRR/IDE 后再
  18 位 ID + rtr）+ 控制（r1/r0 + DLC）+ 数据 0–8 字节 + CRC-15（poly
  0x4599，覆盖 SOF..数据，去填充位流）+ 定界 + ACK 槽 + EOF(7 隐性)；
  SOF..CRC 位流按 5 连同取反填充，解码端去填充；
- CAN FD：FDF 位于经典 r0 位（隐性 = FD；扩展帧位于 r1 位、r0 位变 res），
  帧序 FDF/res/BRS/ESI + DLC；DLC 9–15 → 12/16/20/24/32/48/64 字节；负载
  ≤16 字节用 CRC-17（poly 0x1685B）、≥20 字节用 CRC-21（poly 0x102899），
  覆盖**含动态填充位的线码流**（SOF..数据末位；与经典 CAN 的去填充域不同）；
  CRC 前有 4 位 SBC：3 位格雷码（动态填充计数 mod 8）+ 偶校验位；SBC+CRC
  域改用固定填充——每 4 位域位后 + 末位后各插一颗取反前位的填充位（位置
  固定、与内容无关；CRC17 共 6 颗 / CRC21 共 7 颗）；动态填充域仍止于数据末位；
- 双位速率：BRS 位仍按仲裁速率收发，其采样点（SSP）之后 ESI..CRC 定界符按
  ``data_baud`` 传输，定界符采样点后 ACK 起切回仲裁速率；FD 无远程帧，
  RTR 位变 RRS（恒显性）。

解码错误是事件字段（ADR-004）：stuff / form / no-ack / crc / truncated /
sbc / error-frame。stuff 错误后位流对齐失效 → 本帧立即作废并重同步到
≥10 连续隐性位；其余缺陷单帧标注、码流不断，恢复点 = ≥3 隐性位后的 SOF。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import CanEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"stuff", "form", "no-ack", "sbc", "error-frame"})

_CRC15_POLY = 0x4599
_CRC17_POLY = 0x1685B
_CRC21_POLY = 0x102899

_FD_LEN = {9: 12, 10: 16, 11: 20, 12: 24, 13: 32, 14: 48, 15: 64}


def crc15(bits) -> int:
    """CAN CRC-15（poly 0x4599，无反射/无终值，MSB 先行位流，含 SOF）。"""
    crc = 0
    for b in bits:
        inv = (b & 1) ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if inv:
            crc ^= _CRC15_POLY
    return crc


def crc17(bits) -> int:
    """CAN FD CRC-17（poly 0x1685B；负载 ≤16 字节；覆盖含填充位线码流）。"""
    crc = 0
    for b in bits:
        inv = (b & 1) ^ ((crc >> 16) & 1)
        crc = (crc << 1) & 0x1FFFF
        if inv:
            crc ^= _CRC17_POLY
    return crc


def crc21(bits) -> int:
    """CAN FD CRC-21（poly 0x102899；负载 ≥20 字节；覆盖含填充位线码流）。"""
    crc = 0
    for b in bits:
        inv = (b & 1) ^ ((crc >> 20) & 1)
        crc = (crc << 1) & 0x1FFFFF
        if inv:
            crc ^= _CRC21_POLY
    return crc


def _bits_val(bits: list[int], lo: int, hi: int) -> int:
    v = 0
    for b in bits[lo:hi]:
        v = (v << 1) | b
    return v


def _label(fmt: str, identifier: int, remote: bool, dlc: int, data: list[int],
           fd: bool = False, brs: bool = False, esi: bool = False) -> str:
    head = f"{fmt} "
    if fd:
        head += "FD "
    head += f"0x{identifier:X} "
    if remote:
        head += "RTR "
    if brs:
        head += "BRS "
    if esi:
        head += "ESI "
    head += f"[{dlc}]"
    if data:
        head += " " + " ".join(f"{b:02X}" for b in data[:8])
    return head


class _Sampler:
    """隐→显沿硬同步 + 采样点锚定推进的逐位采样器（支持运行中位速率切换）。

    位流按 隐→显沿 之间的区间推进：区间内按当前位时间 ``_bt`` 逐位采样，
    越过下一条 显性游程起点 即重新锚定（硬同步）；``switch_rate`` 在刚采样
    的位元结束处（= BRS/CRC 定界符采样点）收口，余下位按新位时间铺排。
    """

    def __init__(self, wave: DigitalWave, name: str, dom_t, inv: int,
                 sp: float, bt: float, t_end: float):
        self._wave, self._name, self._inv = wave, name, inv
        self._dom = [float(t) for t in dom_t]
        self._m = len(self._dom)
        self._k = 0
        self._sp = sp
        self._bt = bt
        self._t_end = t_end
        self._t_next: float | None = self._dom[0] + sp * bt if self._m else None

    def switch_rate(self, bt_new: float) -> None:
        """在刚采样的位（BRS / CRC 定界符）采样点处切换位时间。"""
        if self._t_next is None:
            return
        boundary = self._t_next - self._sp * self._bt   # 当前位元结束
        self._bt = bt_new
        self._t_next = boundary + self._sp * bt_new

    def reset_rate(self, bt_new: float) -> None:
        """作废帧后仅改位时间（不重锚；下个 隐→显沿 会硬同步）。"""
        self._bt = bt_new

    def next_bit(self):
        """返回 (采样时刻, 位值)；位流耗尽返回 None。"""
        while self._t_next is not None:
            limit = self._dom[self._k + 1] if self._k + 1 < self._m else self._t_end
            if self._t_next < limit:
                t = self._t_next
                self._t_next = t + self._bt
                return (t, self._wave.level_at(self._name, t) ^ self._inv)
            if self._k + 1 >= self._m:
                self._t_next = None
            else:
                self._k += 1
                self._t_next = self._dom[self._k] + self._sp * self._bt
        return None


@register
class CanDecodeNode:
    TYPE = "can_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "rx": Param("str", default="", doc="CAN 位流通道名（空 = 第 1 通道；缺省低电平=显性）"),
        "baud": Param("float_pos", default=500000.0, doc="仲裁相位位速率 Hz（125k/250k/500k/1M…）"),
        "data_baud": Param("float_pos", default=2000000.0,
                           doc="CAN FD 数据相位位速率 Hz（BRS=1 帧的 ESI..CRC 定界符）"),
        "sample_point": Param("float", default=0.75, lo=0.5, hi=0.9,
                              doc="采样点位置（位周期比例；常见 75%–87.5%）"),
        "invert": Param("bool", default=False,
                        doc="电平取反（CAN_H 探头高电平=显性时勾选）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        name = params["rx"] or (names[0] if names else "")
        if not name or name not in names:
            raise ValueError(f"通道 {name!r} 不存在；可用: {names}")
        inv = 1 if params["invert"] else 0
        bt = 1.0 / float(params["baud"])
        data_bt = 1.0 / float(params["data_baud"])
        sp = float(params["sample_point"])

        # ---- 位采样：隐→显沿硬同步 + 采样点锚定推进（ADR-005，不重采样）----
        e_t, e_lv = wave.edge_stream(name)
        dom_t = e_t[(e_lv ^ inv) == 0]
        smp = _Sampler(wave, name, dom_t, inv, sp, bt, float(wave.t_end))

        # ---- 帧状态机：空闲狩猎 → SOF → 解析，帧间隔显性位 = error/overload ----
        events: list[CanEvent] = []
        recessive_run = 3          # 采集起始视为空闲：首个显性位即 SOF 候选
        while True:
            got = smp.next_bit()
            if got is None:
                break
            t_b, b = got
            if b == 1:
                recessive_run += 1
                continue
            if recessive_run < 3:
                events.append(CanEvent(
                    "can.warn", t_b, t_b,
                    "帧间隔期间出现显性位（error/overload flag）",
                    errors=["error-frame"], ann_class="warn"))
                while True:
                    nxt = smp.next_bit()
                    if nxt is None or nxt[1] == 1:
                        break
                recessive_run = 0
                continue
            ev, recessive_run = _parse_frame(smp, got, bt, data_bt)
            events.append(ev)

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}


def _skip_to_idle(smp: _Sampler, need: int = 10) -> int:
    """跳过作废帧残余位流，直到 ≥need 连续隐性（EOF+帧间隔）。返回隐性游程。"""
    run = 0
    while True:
        got = smp.next_bit()
        if got is None:
            return run
        if got[1] == 1:
            run += 1
            if run >= need:
                return run
        else:
            run = 0


def _tail_recessive_run(raw: list[tuple[float, int]]) -> int:
    run = 0
    for _t, b in reversed(raw):
        if b == 1:
            run += 1
        else:
            break
    return run


def _parse_frame(smp: _Sampler, sof: tuple[float, int],
                 bt_arb: float, bt_data: float):
    """sof = 主循环捕到的 SOF 位（显性）。返回 (事件, 帧尾隐性游程)。"""
    U: list[int] = [sof[1]]    # 去填充后的域内位流（经典：SOF..CRC；FD：SOF..CRC 域）
    T: list[float] = [sof[0]]  # 对应采样时刻
    wire: list[int] = [sof[1]]  # 线码流（含动态填充位；FD CRC 的覆盖域）
    run_bit, run_len = sof[1], 1
    stuff_count = 0            # 已弃置的动态填充位数（FD SBC 校验用）
    errors: list[str] = []
    raw: list[tuple[float, int]] = []

    class _Trunc(Exception):
        pass

    class _Stuff(Exception):
        pass

    def get():
        got = smp.next_bit()
        if got is None:
            raise _Trunc()
        return got

    def collect(target: int) -> None:
        """动态填充域内收集去填充位流到 target 长度（同步维护线码流与计数）。"""
        nonlocal run_bit, run_len, stuff_count
        while len(U) < target:
            t_b, b = get()
            wire.append(b)
            if run_len == 5:
                if b == run_bit:      # 6 连同：填充错，位流对齐失效 → 本帧作废
                    errors.append("stuff")
                    raise _Stuff()
                run_bit, run_len = b, 1   # 合法填充位：弃置并重置游程
                stuff_count += 1
                continue
            U.append(b)
            T.append(t_b)
            if b == run_bit:
                run_len += 1
            else:
                run_bit, run_len = b, 1

    def collect_fixed(total: int, base: int) -> None:
        """FD SBC+CRC 域收集到 total 长度：每读 4 位域位（含末位后）即消费一颗
        固定填充位（取反前一线位；位置固定、与内容无关），弃置后域位进入 U。
        固定填充位不进入 wire（CRC 覆盖域在数据末位即止）。"""
        n = total - base
        prev = wire[-1]           # 上一线位（含数据末尾随填充位）
        while len(U) < total:
            t_b, b = get()
            U.append(b)
            T.append(t_b)
            prev = b
            consumed = len(U) - base
            if consumed % 4 == 0 or consumed == n:
                _t, b = get()
                if b == prev:
                    errors.append("stuff")   # 固定填充位极性错（对齐不受影响）
                else:
                    prev = b

    fmt = None
    identifier = None
    remote = False
    fd = brs = esi = False
    dlc = 0
    data: list[int] = []
    crc_ok = True
    acked = False
    data_start = 0
    data_end = 0
    outcome = "ok"
    try:
        collect(15)
        fmt = "ext" if U[13] else "std"
        identifier = _bits_val(U, 1, 12)
        if fmt == "std":
            remote = U[12] == 1
            collect(16)
            if U[14] == 1:        # r0 位隐性 = FDF → CAN FD 帧
                fd = True
            collect(17)
            if fd:
                brs = U[16] == 1
                if brs:
                    smp.switch_rate(bt_data)   # BRS SSP 起进入数据相位
                collect(22)
                esi = U[17] == 1
                dlc = _bits_val(U, 18, 22)
                if U[15]:         # res 应为显性
                    errors.append("form")
                if U[12]:         # RRS 恒显性（FD 无远程帧）
                    errors.append("form")
                    remote = False
                data_start = 22
                data_end = data_start + 8 * _FD_LEN.get(dlc, dlc)
            else:
                collect(19)
                dlc = _bits_val(U, 15, 19)
                data_start = 19
                data_end = data_start + (0 if remote else 8 * dlc)
        else:
            identifier = None     # 29 位 ID 未拼齐前不作数（截断/作废走告警路径）
            collect(34)
            identifier = (_bits_val(U, 1, 12) << 18) | _bits_val(U, 14, 32)
            if U[12] == 0:
                errors.append("form")     # SRR 应为隐性
            if U[33] == 1:        # FDF（经典 r1 位）→ CAN FD 帧
                fd = True
            collect(35)
            if fd:
                if U[34]:         # res 应为显性
                    errors.append("form")
                collect(36)
                brs = U[35] == 1
                if brs:
                    smp.switch_rate(bt_data)   # BRS SSP 起进入数据相位
                collect(41)
                esi = U[36] == 1
                dlc = _bits_val(U, 37, 41)
                if U[32]:         # RRS 恒显性
                    errors.append("form")
                    remote = False
                data_start = 41
                data_end = data_start + 8 * _FD_LEN.get(dlc, dlc)
            else:
                remote = U[32] == 1
                if U[34] == 1:    # 经典 r0 应为显性
                    errors.append("form")
                collect(39)
                dlc = _bits_val(U, 35, 39)
                data_start = 39
                data_end = data_start + (0 if remote else 8 * dlc)
        if not fd and dlc > 8:    # 经典 CAN 无此长度 → 无法定位 CRC，作废
            errors.append("form")
            raise _Stuff()
        collect(data_end)
        data_bits = U[data_start:data_end]
        data = [_bits_val(data_bits, k, k + 8)
                for k in range(0, len(data_bits) - 7, 8)]  # MSB 先行打包成字节
        if fd:
            if run_len == 5:      # 数据末 5 连同 → SBC 前仍有动态填充位
                t_b, b = get()
                if b == run_bit:  # 该填充位必须反相，否则同 6 连同
                    errors.append("stuff")
                    raise _Stuff()
                run_bit, run_len = b, 1
                stuff_count += 1
                wire.append(b)    # 属 CRC 覆盖域（含填充位的线码流）
            crc_bits = wire[:]    # CRC 覆盖含动态填充位的线码流（SOF..数据末位）
            n_crc = 17 if data_end - data_start <= 16 * 8 else 21
            collect_fixed(data_end + 4 + n_crc, data_end)
            g2, g1, g0, p = U[data_end:data_end + 4]
            count = (g2 << 2) | ((g2 ^ g1) << 1) | (g2 ^ g1 ^ g0)   # 格雷码还原
            if count != stuff_count % 8 or p != (g2 ^ g1 ^ g0):
                errors.append("sbc")
            crc = crc17 if n_crc == 17 else crc21
            crc_ok = crc(crc_bits) == _bits_val(U, data_end + 4, data_end + 4 + n_crc)
            if not crc_ok:
                errors.append("crc")
        else:
            collect(data_end + 15)
            if run_len == 5:      # ISO：CRC 序列末游程为 5 → 定界符前有填充位
                t_b, b = get()
                if b == run_bit:  # 该填充位必须反相，否则同 6 连同
                    errors.append("stuff")
                    raise _Stuff()
                run_bit, run_len = b, 1   # 合法填充位：弃置，原始位流自此起读
            crc_ok = crc15(U[:data_end]) == _bits_val(U, data_end, data_end + 15)
            if not crc_ok:
                errors.append("crc")
        raw.append(get())         # CRC 定界符（FD 帧为数据相最后一位）
        if fd and brs:
            smp.switch_rate(bt_arb)   # 定界符 SSP 起切回仲裁速率
        while len(raw) < 10:      # ACK 槽 + ACK 定界 + 7×EOF
            raw.append(get())
        acked = raw[1][1] == 0
        if not acked:
            errors.append("no-ack")
        if raw[0][1] != 1 or raw[2][1] != 1:
            errors.append("form")
        if any(b == 0 for _t, b in raw[3:]):
            errors.append("error-frame")  # EOF 期间显性 = 错误帧覆盖
    except _Trunc:
        outcome = "trunc"
        errors.append("truncated")
        crc_ok = False            # 校验未完成（与 events.py 字段语义一致）
    except _Stuff:
        outcome = "abort"
        crc_ok = False            # 帧未走完 → 校验未完成
        if fd and brs:
            smp.reset_rate(bt_arb)   # 作废帧残余按仲裁位时间重同步

    if identifier is None:        # 仲裁未解出：只能发告警
        if outcome == "abort":
            run = _skip_to_idle(smp)
            return (CanEvent("can.warn", T[0] if T else 0.0, T[-1] if T else 0.0,
                             "位填充错误（帧作废，重同步）",
                             errors=list(errors), ann_class="warn"), run)
        return (CanEvent("can.warn", T[0] if T else 0.0, T[-1] if T else 0.0,
                         "帧截断（未完成仲裁）",
                         errors=list(errors) or ["truncated"], ann_class="warn"), 0)

    if outcome in ("abort", "trunc"):
        if outcome == "abort":
            run = _skip_to_idle(smp)
        else:
            run = 0
        ev = CanEvent("can.frame", T[0] if T else 0.0, T[-1] if T else 0.0,
                      _label(fmt, identifier, remote, dlc, data, fd, brs, esi),
                      errors=list(errors), ann_class="err",
                      fmt=fmt, identifier=identifier, remote=remote,
                      dlc=dlc, data_bytes=list(data),
                      acked=False, crc_ok=crc_ok, fd=fd, brs=brs, esi=esi)
        return ev, (_tail_recessive_run(raw[3:]) if outcome == "trunc" else run)

    ev = CanEvent("can.frame", T[0], raw[-1][0],
                  _label(fmt, identifier, remote, dlc, data, fd, brs, esi),
                  errors=list(errors),
                  ann_class="data" if not errors else "err",
                  fmt=fmt, identifier=identifier, remote=remote,
                  dlc=dlc, data_bytes=list(data),
                  acked=acked, crc_ok=crc_ok, fd=fd, brs=brs, esi=esi)
    return ev, _tail_recessive_run(raw[3:])
