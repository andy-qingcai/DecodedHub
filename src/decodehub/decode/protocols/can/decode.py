"""CAN 2.0A/2.0B 被动解码器。

协议事实（ISO 11898-1 / Bosch CAN 2.0B）：
- 差分总线取单端位流：显性(dominant)=0、隐性(recessive)=1，空闲/帧间为隐性；
  ``invert`` 覆盖探头极性（CAN_H 阈值取样常见高电平=显性）；
- 异步 NRZ 无时钟线：每个 隐→显 沿做**硬同步**（真接收机语义，含 ACK 槽与
  帧内填充位），在 ``sample_point``（缺省 75%）处采样——填充域内同步点间隔
  ≤6 位（填充规则保证），发端钟差被逐段吸收；
- 帧结构（MSB 先行）：SOF + 仲裁（11 位 ID + RTR，扩展帧在 SRR/IDE 后再
  18 位 ID + rtr）+ 控制（r1/r0 + DLC）+ 数据 0–8 字节 + CRC-15（poly
  0x4599，覆盖 SOF..数据，未填充位流）+ 定界 + ACK 槽 + EOF(7 隐性)；
  SOF..CRC 位流按 5 连同取反填充，解码端去填充；
- 边界：CAN FD（r0/FDF 隐性）→ ``can-fd`` 告警 + 跳过重同步，不做 FD 解码。

解码错误是事件字段（ADR-004）：stuff / form / no-ack / crc / truncated /
can-fd / error-frame。stuff 错误后位流对齐失效 → 本帧立即作废并重同步到
≥10 连续隐性位；其余缺陷单帧标注、码流不断，恢复点 = ≥3 隐性位后的 SOF。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import CanEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"stuff", "form", "no-ack", "can-fd", "error-frame"})

_CRC_POLY = 0x4599


def crc15(bits) -> int:
    """CAN CRC-15（poly 0x4599，无反射/无终值，MSB 先行位流，含 SOF）。"""
    crc = 0
    for b in bits:
        inv = (b & 1) ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if inv:
            crc ^= _CRC_POLY
    return crc


def _bits_val(bits: list[int], lo: int, hi: int) -> int:
    v = 0
    for b in bits[lo:hi]:
        v = (v << 1) | b
    return v


def _label(fmt: str, identifier: int, remote: bool, dlc: int, data: list[int]) -> str:
    head = f"{fmt} 0x{identifier:X} " + ("RTR " if remote else "") + f"[{dlc}]"
    if data:
        head += " " + " ".join(f"{b:02X}" for b in data[:8])
    return head


@register
class CanDecodeNode:
    TYPE = "can_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "rx": Param("str", default="", doc="CAN 位流通道名（空 = 第 1 通道；缺省低电平=显性）"),
        "baud": Param("float_pos", default=500000.0, doc="位速率 Hz（125k/250k/500k/1M…）"),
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
        sp = float(params["sample_point"])

        # ---- 位采样：隐→显沿硬同步 + 采样点锚定推进（ADR-005，不重采样）----
        e_t, e_lv = wave.edge_stream(name)
        dom_t = e_t[(e_lv ^ inv) == 0]
        bits: list[tuple[float, int]] = []
        t_next = None
        m = len(dom_t)
        for k in range(m):
            s = float(dom_t[k])
            if t_next is None:
                t_next = s + sp * bt
            if k + 1 < m:
                limit = min(float(dom_t[k + 1]), float(wave.t_end))
            else:
                limit = float(wave.t_end)
            while t_next < limit:
                bits.append((t_next, wave.level_at(name, t_next) ^ inv))
                t_next += bt
            if k + 1 < m:
                t_next = float(dom_t[k + 1]) + sp * bt

        # ---- 帧状态机：空闲狩猎 → SOF → 解析，帧间隔显性位 = error/overload ----
        events: list[CanEvent] = []
        recessive_run = 3          # 采集起始视为空闲：首个显性位即 SOF 候选
        i = 0
        while i < len(bits):
            t_b, b = bits[i]
            if b == 1:
                recessive_run += 1
                i += 1
                continue
            if recessive_run < 3:
                events.append(CanEvent(
                    "can.warn", t_b, t_b,
                    "帧间隔期间出现显性位（error/overload flag）",
                    errors=["error-frame"], ann_class="warn"))
                while i < len(bits) and bits[i][1] == 0:
                    i += 1
                recessive_run = 0
                continue
            ev, i, recessive_run = _parse_frame(bits, i)
            events.append(ev)

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}


def _skip_to_idle(bits: list[tuple[float, int]], i: int, need: int = 10):
    """跳过作废帧残余位流，直到 ≥need 连续隐性（EOF+帧间隔）。
    返回 (next_i, recessive_run)。"""
    run = 0
    while i < len(bits):
        if bits[i][1] == 1:
            run += 1
            if run >= need:
                return i + 1, run
        else:
            run = 0
        i += 1
    return i, run


def _tail_recessive_run(raw: list[tuple[float, int]]) -> int:
    run = 0
    for _t, b in reversed(raw):
        if b == 1:
            run += 1
        else:
            break
    return run


def _parse_frame(bits: list[tuple[float, int]], i: int):
    """bits[i] = SOF（显性）。返回 (事件, next_i, recessive_run)。"""
    n = len(bits)
    sof_t = bits[i][0]
    U: list[int] = []          # 去填充后的域内位流
    T: list[float] = []        # 对应采样时刻
    j = i
    run_bit, run_len = -1, 0
    errors: list[str] = []

    class _Trunc(Exception):
        pass

    class _Stuff(Exception):
        pass

    class _Fd(Exception):
        pass

    def collect(target: int) -> None:
        """填充域内收集未填充位流到 target 长度。"""
        nonlocal j, run_bit, run_len
        while len(U) < target:
            if j >= n:
                raise _Trunc()
            t_b, b = bits[j]
            j += 1
            if run_len == 5:
                if b == run_bit:      # 6 连同：填充错，位流对齐失效 → 本帧作废
                    errors.append("stuff")
                    raise _Stuff()
                run_bit, run_len = b, 1   # 合法填充位：弃置并重置游程
                continue
            U.append(b)
            T.append(t_b)
            if b == run_bit:
                run_len += 1
            else:
                run_bit, run_len = b, 1

    fmt = None
    identifier = None
    remote = False
    dlc = 0
    data: list[int] = []
    crc_ok = True
    acked = False
    data_start = 0
    raw: list[tuple[float, int]] = []
    outcome = "ok"
    try:
        collect(14)
        fmt = "ext" if U[13] else "std"
        if fmt == "std":
            remote = U[12] == 1
            collect(15)
            if U[14] == 1:        # r0 隐性 = FDF → CAN FD
                raise _Fd()
            collect(19)
            dlc = _bits_val(U, 15, 19)
            identifier = _bits_val(U, 1, 12)
            data_start = 19
        else:
            collect(33)
            remote = U[32] == 1
            identifier = (_bits_val(U, 1, 12) << 18) | _bits_val(U, 14, 32)
            if U[12] == 0:
                errors.append("form")     # SRR 应为隐性
            collect(35)
            if U[34] == 1:        # r0/FDF → CAN FD
                raise _Fd()
            if U[33] == 1:        # r1 应为显性
                errors.append("form")
            collect(39)
            dlc = _bits_val(U, 35, 39)
            data_start = 39
        if dlc > 8:               # 经典 CAN 无此长度 → 无法定位 CRC，作废
            errors.append("form")
            raise _Stuff()
        data_end = data_start + (0 if remote else 8 * dlc)
        collect(data_end)
        data_bits = U[data_start:data_end]
        data = [_bits_val(data_bits, k, k + 8)
                for k in range(0, len(data_bits) - 7, 8)]  # MSB 先行打包成字节
        collect(data_end + 15)
        if run_len == 5:          # ISO：CRC 序列末游程为 5 → 定界符前有填充位
            if j >= n:
                raise _Trunc()
            t_b, b = bits[j]
            j += 1
            if b == run_bit:      # 该填充位必须反相，否则同 6 连同
                errors.append("stuff")
                raise _Stuff()
            run_bit, run_len = b, 1   # 合法填充位：弃置，原始位流自此起读
        crc_ok = crc15(U[:data_end]) == _bits_val(U, data_end, data_end + 15)
        if not crc_ok:
            errors.append("crc")
        while len(raw) < 10 and j < n:    # CRC 定界 + ACK 槽 + ACK 定界 + 7×EOF
            raw.append(bits[j])
            j += 1
        if len(raw) < 10:
            raise _Trunc()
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
    except _Fd:
        outcome = "fd"

    if outcome == "fd":
        ni, run = _skip_to_idle(bits, j)
        return (CanEvent("can.warn", sof_t, T[-1] if T else sof_t,
                         "CAN FD 帧（r0/FDF 隐性）——本实现不解码",
                         errors=["can-fd"], ann_class="warn"),
                ni, run)

    if identifier is None:        # 仲裁未解出：只能发告警
        if outcome == "abort":
            ni, run = _skip_to_idle(bits, j)
            return (CanEvent("can.warn", sof_t, T[-1] if T else sof_t,
                             "位填充错误（帧作废，重同步）",
                             errors=list(errors), ann_class="warn"),
                    ni, run)
        return (CanEvent("can.warn", sof_t, T[-1] if T else sof_t,
                         "帧截断（未完成仲裁）",
                         errors=list(errors) or ["truncated"], ann_class="warn"),
                len(bits), 0)

    if outcome in ("abort", "trunc"):
        if outcome == "abort":
            ni, run = _skip_to_idle(bits, j)
        else:
            ni, run = len(bits), 0
        ev = CanEvent("can.frame", sof_t, T[-1] if T else sof_t,
                      _label(fmt, identifier, remote, dlc, data),
                      errors=list(errors), ann_class="err",
                      fmt=fmt, identifier=identifier, remote=remote,
                      dlc=dlc, data_bytes=list(data),
                      acked=False, crc_ok=crc_ok)
        return ev, ni, (_tail_recessive_run(raw[3:]) if outcome == "trunc" else run)

    ev = CanEvent("can.frame", sof_t, raw[-1][0],
                  _label(fmt, identifier, remote, dlc, data),
                  errors=list(errors),
                  ann_class="data" if not errors else "err",
                  fmt=fmt, identifier=identifier, remote=remote,
                  dlc=dlc, data_bytes=list(data),
                  acked=acked, crc_ok=crc_ok)
    return ev, j, _tail_recessive_run(raw[3:])
