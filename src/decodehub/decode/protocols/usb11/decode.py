"""USB 1.1 LS/FS 被动包级解码器（原理见同目录 README.md）。

协议事实（USB 1.1 spec §8 序列化；只做包级，不做事务/枚举/hub 语义）：
- 差分对 D+/D− → 线状态：D+≠D− 为 J/K（FS：J = D+ 高；LS：J = D− 高，
  ``speed`` 决定极性）；D+=D−=0 → SE0（复位/EOP）；D+=D−=1 → SE1（错误 `se1`）。
- NRZI：0 翻转、1 保持，空闲 J；位填充：PID..CRC 域内 6 连 1 后插 0
  （SYNC/EOP 不填充——因此**每 ≤7 位必有一次翻转**）。
- 包 = SYNC(KJKJKJKK) + PID(4 位 PID + 4 位反码，反码错 → `pid`) + 域 + EOP：
  token(IN/OUT/SETUP)：addr[6:0]+endp[3:0]（LSB 先行）+ CRC5（x⁵+x²+1，
  init 0x1F，取反后 MSB 先行上线；错 → `crc5`）；SOF：11 位帧号 + CRC5；
  data(DATA0/DATA1/DATA2/MDATA)：0–1023 字节（每字节 LSB 先行）+ CRC16
  （x¹⁶+x¹⁵+x²+1，反射 0xA001，init 0xFFFF，取反后 MSB 先行上线；错 →
  `crc16`）；handshake(ACK/NAK/STALL/NYET/PRE)：PID 即整包。
  EOP = SE0,SE0,J；token/SOF/handshake 域收满后不见 SE0 → `no_eop`。

解码跳变驱动（ADR-005，不重采样）：D+/D− 双通道沿合并为线状态跳变序列；
NRZI 翻转只发生在位边界 → 相邻跳变间隔 round(Δt/bit_t) 即其间位数。bit_t
逐包从 SYNC 的 6 个等间隔沿取中位数估计，并用标称速率 0.5–2× 界定（fs/ls
不可混接；钟差在 ≤8 位的翻转间隔内被逐沿锚定吸收，见 README）。位流经
6 连 1 去填充（第 7 位应为 0 并弃置；非 0 → `bitstuff`，该位保留、同游程
只报一次）。数据包长度由 EOP 界定（读至 SE0，末 16 位为 CRC16；>1023 字节
仍未终止 → `no_eop`）。解码错误是事件字段（ADR-004），永不中断；恢复点 =
下一个 SYNC（空闲 J→K 沿）。
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ....shared.waves import DigitalWave
from .bitops import (J, K, SE0, SE1, NOMINAL_BIT_T, PID_NAMES, crc16, crc5,
                     levels_to_state, lsb_val, msb_val, pid_class)
from .events import Usb11Event
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes

register_error_codes({"bitstuff", "pid", "crc5", "crc16", "no_eop", "se1"})

_SYNC_STATES = (K, J, K, J, K, J, K)   # SYNC 前 7 位（bit7 = 保持，无沿）


def _warn(t_start: float, t_end: float, label: str, errors: list[str]) -> Usb11Event:
    return Usb11Event("usb11.warn", t_start, t_end, label,
                      errors=list(errors), ann_class="warn")


def _partial(cls: str, name: str, pid_byte: int, raw: list[int],
             errors: list[str], t_start: float, t_end: float) -> Usb11Event:
    """token/SOF 残包事件：已收满的域照常解出（诚实降级），crc_ok=False（未完成）。"""
    if cls == "sof":
        frame = lsb_val(raw, 8, 19) if len(raw) >= 19 else None
        return Usb11Event(
            "usb11.sof", t_start, t_end,
            "SOF ?" if frame is None else f"SOF {frame}",
            errors=list(errors), ann_class="err",
            pid=name, pid_byte=pid_byte, frame=frame, crc_ok=False)
    addr = lsb_val(raw, 8, 15) if len(raw) >= 15 else None
    endp = lsb_val(raw, 15, 19) if len(raw) >= 19 else None
    label = "?"
    if addr is not None:
        label = f"{name} 0x{addr:02X}." + ("?" if endp is None else f"{endp}")
    return Usb11Event(
        "usb11.token", t_start, t_end, label,
        errors=list(errors), ann_class="err",
        pid=name, pid_byte=pid_byte, addr=addr, endp=endp, crc_ok=False)


def _merge_states(wave: DigitalWave, dp: str, dm: str, fs: bool):
    """双通道沿合并为线状态跳变序列。

    返回 (采集起点状态, 跳变时刻数组, 跳变后状态列表)；同一时刻的双通道沿
    合并为一次状态跳变，未引起状态变化的沿丢弃。不做毛刺剔除（D+/D− 应为
    同步采样；已知局限见 README）。
    """
    t_dp, lv_dp = wave.edge_stream(dp)
    t_dm, lv_dm = wave.edge_stream(dm)
    cur_dp = int((wave.initial >> wave.bit_index(dp)) & 1)
    cur_dm = int((wave.initial >> wave.bit_index(dm)) & 1)
    init = levels_to_state(cur_dp, cur_dm, fs)
    edges = sorted(
        [(float(t), 0, int(l)) for t, l in zip(t_dp, lv_dp)]
        + [(float(t), 1, int(l)) for t, l in zip(t_dm, lv_dm)]
    )
    times: list[float] = []
    states: list[int] = []
    k = 0
    while k < len(edges):
        t = edges[k][0]
        while k < len(edges) and edges[k][0] == t:
            _, ch, lv = edges[k]
            if ch == 0:
                cur_dp = lv
            else:
                cur_dm = lv
            k += 1
        st = levels_to_state(cur_dp, cur_dm, fs)
        if not states or states[-1] != st:
            times.append(t)
            states.append(st)
    return init, np.asarray(times, dtype=np.float64), states


def _parse_packet(times, states, i0: int, t_end: float, nominal_bt: float,
                  tol: float):
    """从 SYNC 候选沿 i0 解析一个包。

    返回 (事件列表, 续扫下标, 续扫线状态)；不是合法 SYNC 返回 None（主循环
    跳过该沿继续狩猎）。恢复点恒为下一个 SYNC。
    """
    n = len(times)
    if i0 + 7 > n or tuple(states[i0:i0 + 7]) != _SYNC_STATES:
        return None
    iv = [float(times[i0 + k + 1] - times[i0 + k]) for k in range(6)]
    srt = sorted(iv)
    bt = (srt[2] + srt[3]) / 2.0                     # 6 个位间隔的中位数
    if any(abs(v - bt) > tol * bt for v in iv):
        return None
    if not 0.5 * nominal_bt <= bt <= 2.0 * nominal_bt:
        return None                                  # fs/ls 不混接（标称速率界定）

    errors: list[str] = []
    t_start = float(times[i0])
    i = i0 + 7
    t_anchor = float(times[i0 + 6])                  # 锚 = SYNC bit6 边界（第 7 个沿）
    st = K
    raw: list[int] = []                              # 去填充前的线上位流（SYNC bit7 之后）
    run = 0                                          # 填充域内 1 游程
    violated = False                                 # 同一 6 连 1 游程只报一次 bitstuff
    debt = 1                                         # SYNC bit7（保持位）挂在首个跳变位距里

    def take():
        """消费下一条跳变：返回 (位距, 时刻, 新状态)；无沿返回 None。

        位距 j = round(Δt/bit_t) − SYNC 债（首跳变的间隔里含 SYNC bit7 保持位）。
        """
        nonlocal i, t_anchor, st, debt
        if i >= n:
            return None
        t = float(times[i])
        s = states[i]
        i += 1
        j = int(round((t - t_anchor) / bt))
        if j < 1:
            j = 1
        j -= debt
        debt = 0
        t_anchor = t
        st = s
        return j, t, s

    def push(b: int) -> None:
        """去填充：6 连 1 后的 0 弃置（合法填充位）；非 0 → `bitstuff`（保留该位）。"""
        nonlocal run, violated
        if run == 6:
            if b == 0:
                run, violated = 0, False
                return
            if not violated:
                errors.append("bitstuff")
                violated = True
        raw.append(b)
        if b == 1:
            run += 1
        else:
            run, violated = 0, False

    def feed(j: int) -> None:
        """一个跳变间隔的位产出：j−1 个保持 1 + 1 个翻转 0（NRZI 仅位边界翻转）。"""
        for _ in range(max(j - 1, 0)):
            push(1)
        push(0)

    def holds(j: int) -> None:
        """SE0（EOP）沿前的保持位产出：j−1 个 1——EOP 沿不是位翻转，无尾随 0。"""
        for _ in range(max(j - 1, 0)):
            push(1)

    def eop():
        """EOP 校验 = SE0（≥0.5 bit_t）后回 J。返回 (事件末时刻, 续扫下标, 续扫状态)。

        域循环若恰在 SE0 沿收满（st == SE0）则 SE0 已消费、t_anchor 即 SE0 时刻；
        否则在此消费。SE0 缺席/过短/不回 J → `no_eop`；冒犯沿不消费（留给主
        循环狩猎，下一包的 SYNC 候选不被吃掉）。采集尾落在 SE0 中视为包体完整。
        """
        nonlocal i, st
        if st == SE0:
            t_se0 = t_anchor                 # SE0 已被域循环消费
        else:
            if i >= n:
                errors.append("truncated")
                return t_end, i, st
            t_se0 = float(times[i])
            if states[i] != SE0:
                errors.append("no_eop")
                return t_se0, i, st
            i += 1
        if i >= n:
            return t_end, i, st
        t_ret, s_ret = float(times[i]), states[i]
        if s_ret != J or (t_ret - t_se0) < 0.5 * bt:
            errors.append("no_eop")
            return t_ret, i, st
        i += 1
        st = J
        return t_ret, i, st

    # ---- PID：8 位（4 位 PID + 4 位反码，反码错 / 不可识别 → `pid`）----
    while len(raw) < 8:
        got = take()
        if got is None:
            return [_warn(t_start, t_end, "包未完成（采集尾截断）",
                          ["truncated"])], i, st
        j, t, s = got
        if s == SE1:
            return [_warn(t_start, t, "包未完成（SE1）", ["se1"])], i, st
        if s == SE0:
            holds(j)                     # 补齐 EOP 前的保持位
            if len(raw) < 8:
                return [_warn(t_start, t, "包未完成（提前 EOP）",
                              ["truncated"])], i, st
            break                        # 域恰好收满：该 SE0 即 EOP 起点
        feed(j)

    pid = lsb_val(raw, 0, 4)
    chk = lsb_val(raw, 4, 8)
    pid_byte = pid | chk << 4
    name = PID_NAMES.get(pid)
    cls = pid_class(name)
    if chk != (~pid & 0xF):
        errors.append("pid")
    if cls is None:
        if "pid" not in errors:
            errors.append("pid")
        return [Usb11Event("usb11.warn", t_start, t_anchor + bt,
                           f"未识别 PID（线上字节 0x{pid_byte:02X}）",
                           errors=list(errors), ann_class="warn",
                           pid_byte=pid_byte)], i, st

    # ---- handshake：PID 即整包，随后 EOP ----
    if cls == "handshake":
        t_end_ev, i2, st2 = eop()
        return [Usb11Event("usb11.handshake", t_start, t_end_ev, name,
                           errors=list(errors),
                           ann_class="err" if errors else "ack",
                           pid=name, pid_byte=pid_byte, crc_ok=None)], i2, st2

    # ---- data：负载由 EOP 界定（逐位读至 SE0，末 16 位为 CRC16）----
    if cls == "data":
        truncated = False
        overflow = False
        end_ev: float | None = None
        while True:
            if len(raw) - 8 > (1023 + 16) * 8:       # 超 1023 字节仍无 EOP
                errors.append("no_eop")
                overflow = True
                break
            got = take()
            if got is None:
                errors.append("truncated")
                truncated, end_ev = True, t_end
                break
            j, t, s = got
            if s == SE1:
                errors.append("se1")
                truncated, end_ev = True, t
                break
            if s == SE0:
                holds(j)                     # 补齐 EOP 前的保持位（含 CRC 末位）
                # SE0 即终止符；EOP 完整性 = SE0 后回 J（≥0.5 bit_t）
                if i >= n:
                    end_ev = t_end
                else:
                    t_ret, s_ret = float(times[i]), states[i]
                    if s_ret != J or (t_ret - t_anchor) < 0.5 * bt:
                        errors.append("no_eop")
                        end_ev = t_ret               # SE0 已消费；残留态交主循环
                    else:
                        i += 1
                        st = J
                        end_ev = t_ret
                break
            feed(j)
        body = raw[8:]
        if overflow:
            payload_bits, crc_ok = body[:1023 * 8], False
        elif truncated:
            payload_bits, crc_ok = body, False       # CRC 未收齐：全按负载诚实呈现
            if len(payload_bits) % 8:
                payload_bits = payload_bits[:len(payload_bits) // 8 * 8]
        elif len(body) >= 16:
            payload_bits = body[:-16]
            crc_ok = msb_val(body, len(body) - 16) == (~crc16(payload_bits) & 0xFFFF)
            if not crc_ok:
                errors.append("crc16")
            if len(payload_bits) % 8:                # 负载未落在字节边界（对齐被破坏）
                errors.append("truncated")
                payload_bits = payload_bits[:len(payload_bits) // 8 * 8]
        else:                                        # PID 后不足 CRC 长度即遇 EOP
            errors.append("truncated")
            payload_bits, crc_ok = [], False
        data_bytes = [lsb_val(payload_bits, k, k + 8)
                      for k in range(0, len(payload_bits) - 7, 8)]
        hexs = " ".join(f"{b:02X}" for b in data_bytes[:8])
        label = f"{name} [{len(data_bytes)}]" + (f" {hexs}" if hexs else "")
        if end_ev is None:                           # overflow 出口
            end_ev = t_anchor + bt
        return [Usb11Event("usb11.data", t_start, end_ev, label,
                           errors=list(errors),
                           ann_class="err" if errors else "data",
                           pid=name, pid_byte=pid_byte,
                           data_bytes=data_bytes, crc_ok=crc_ok)], i, st

    # ---- token / SOF：11 位域 + 5 位 CRC（CRC 线序 MSB 先行）----
    while len(raw) < 24:
        got = take()
        if got is None:
            errors.append("truncated")
            return [_partial(cls, name, pid_byte, raw, errors, t_start, t_end)], i, st
        j, t, s = got
        if s == SE1:
            errors.append("se1")
            return [_partial(cls, name, pid_byte, raw, errors, t_start, t)], i, st
        if s == SE0:
            holds(j)                     # 补齐 EOP 前的保持位（st → SE0，eop() 接力）
            if len(raw) < 24:
                errors.append("truncated")
                return [_partial(cls, name, pid_byte, raw, errors, t_start, t)], i, st
            break                        # 域恰好收满：该 SE0 即 EOP 起点
        feed(j)

    crc_ok = msb_val(raw, 19, 24) == (~crc5(raw[8:19]) & 0x1F)
    if not crc_ok:
        errors.append("crc5")
    if cls == "sof":
        frame = lsb_val(raw, 8, 19)
        kind, label, extra = "usb11.sof", f"SOF {frame}", {"frame": frame}
    else:
        addr, endp = lsb_val(raw, 8, 15), lsb_val(raw, 15, 19)
        kind = "usb11.token"
        label = f"{name} 0x{addr:02X}.{endp}"
        extra = {"addr": addr, "endp": endp}
    t_end_ev, i2, st2 = eop()
    return [Usb11Event(kind, t_start, t_end_ev, label,
                       errors=list(errors),
                       ann_class="err" if errors else "start",
                       pid=name, pid_byte=pid_byte, crc_ok=crc_ok,
                       **extra)], i2, st2


def _decode_stream(times, states, init: int, t_end: float,
                   nominal_bt: float, tol: float) -> list[Usb11Event]:
    """狩猎主循环：空闲 J（或残 SE0）后的 K 沿作 SYNC 候选；SE1 游程合并告警。"""
    events: list[Usb11Event] = []
    n = len(times)
    i = 0
    cur = init
    while i < n:
        s = states[i]
        if s == K and cur in (J, SE0):
            res = _parse_packet(times, states, i, t_end, nominal_bt, tol)
            if res is None:
                cur = s
                i += 1
            else:
                evs, i, cur = res
                events.extend(evs)
            continue
        if s == SE1:
            j = i
            while j < n and states[j] == SE1:
                j += 1
            events.append(_warn(float(times[i]),
                                float(times[j]) if j < n else t_end,
                                "SE1（非法差分状态）", ["se1"]))
            cur = SE1
            i = j
            continue
        cur = s
        i += 1
    return events


@register
class Usb11DecodeNode:
    TYPE = "usb11_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "dp": Param("str", default="", doc="D+ 通道名（空 = 第 1 通道）"),
        "dm": Param("str", default="", doc="D− 通道名（空 = 第 2 通道）"),
        "speed": Param("enum", default="fs", choices=("fs", "ls"),
                       doc="总线速率：fs=12 Mbps（J = D+ 高）/ ls=1.5 Mbps（J = D− 高）"),
        "tolerance": Param("float", default=0.35, lo=0.05, hi=0.9,
                           doc="SYNC 位间隔一致性与位时间估计容差（相对偏差；另以标称"
                               "速率 0.5–2× 界定，fs/ls 不混接）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        dp = params["dp"] or (names[0] if names else "")
        dm = params["dm"] or (names[1] if len(names) > 1 else "")
        if not dp or dp not in names:
            raise ValueError(f"D+ 通道 {dp!r} 不存在；可用: {names}")
        if not dm or dm not in names:
            raise ValueError(f"D− 通道 {dm!r} 不存在；可用: {names}")
        if dp == dm:
            raise ValueError(f"D+/D− 须为两个不同通道，得 {dp!r}")
        fs = params["speed"] == "fs"
        init, times, states = _merge_states(wave, dp, dm, fs)
        events = _decode_stream(times, states, init, float(wave.t_end),
                                NOMINAL_BIT_T[params["speed"]],
                                float(params["tolerance"]))
        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
