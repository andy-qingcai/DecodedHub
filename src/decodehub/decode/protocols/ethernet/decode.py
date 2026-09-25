"""Ethernet 10BASE-T 被动解码器。

协议事实（IEEE 802.3 Clause 7/14，10 Mbit/s）：
- 差分对 TD+/TD− 携带 Manchester 双相码：每位中间必有跳变，跳变方向定义位值。
  本插件采用 IEEE 802.3 惯例：**位中间 负→正（低→高）跳变 = 1，正→负 = 0**；
  探头/收发器极性接反时编码与解码同时取反仍自洽（被动解码本就需标定）。
- 10BASE-T 空闲 = 无差分信号（TD+ 与 TD− 同电位，数字探头上双双为 0）；
  发送期间差分恒非零——因此 ``tdp XOR tdm`` 是天然的**帧包络**：包络上升 =
  前导码首半位起点，包络下降 = FCS 末半位终点，帧间空闲（IFG）即包络间隙。
- 字节线上 LSB 先行、多字节字段 MSB 字节先行；前导码 7×0x55（线上 1010…）
  + SFD 0xD5（线上 1010_101**1**）——前导码全程位交替，SFD 末两位打破交替，
  即**首个相邻同值位对**给出 SFD 终点（对前导码缺损/相位未知天然鲁棒）。
- MAC 帧：dst(6)/src(6)/Type-or-Length(2)。≥0x0600 → EtherType（0x8100 单
  VLAN tag 透传并标记 vid）；≤1500 → 长度域 + LLC。负载 46..1500，不足 46
  由发送方填充；FCS-4 = CRC-32（反射实现，线上低字节在前）覆盖 dst..payload。
  合法帧 64..1518 字节（含 FCS；VLAN 帧上限 1522）。

解码错误是事件字段（ADR-004）：fcs / runt / giant / alignment /
code-violation / preamble / length。单帧缺陷不中断解码：恢复点 = 下一个
包络段（线路回空闲即重新同步，无需显式追赶逻辑）。

时钟恢复：包络段内极性线跳变间隔 ∈ {T2, 2T2}（T2 = 半位 50 ns；同值位对
产生 T2 间隔，位值翻转产生 2T2）。T2 = 「<1.5×最小间隔」集合的中值（uart
auto-baud 同款）；逐位以**上一个实测中间跳变**重锚（ADR-005，不重采样），
收端钟差逐位吸收、不累积。纯交替位流（无同值位对，如无 SFD 的纯前导码）
最小间隔退化为 2T2，时钟恢复失效——README 声明该边界。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import zlib

from ....shared.waves import DigitalWave
from .events import EthernetEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"fcs", "runt", "giant", "alignment", "code-violation", "length"})

_BIT_T = 1e-7           # 10BASE-T 位时间（秒）
_MIN_RUN_BITS = 8       # 短于此位数的包络段按毛刺/链路脉冲发 warn
_SCAN_SFD_BITS = 64     # 前导码+SFD 的标准总位数；SFD 扫描上限
_MIN_FRAME = 64         # 合法帧最小字节数（含 FCS）
_MAX_FRAME = 1518       # 合法帧最大字节数（含 FCS；VLAN 帧为 1522）
_MAX_VLAN_FRAME = 1522
_MIN_PAYLOAD = 46       # 发送方填充下限（不含 FCS、不含 VLAN tag）


def _mac_str(v: int) -> str:
    return ":".join(f"{(v >> k) & 0xFF:02X}" for k in (40, 32, 24, 16, 8, 0))


def _label(ev: EthernetEvent) -> str:
    s = f"{_mac_str(ev.dst_mac)} > {_mac_str(ev.src_mac)}"
    if ev.vlan:
        s += f" vlan{ev.vid}"
    if ev.llc:
        s += f" len={ev.length}"
    else:
        s += f" type=0x{ev.ethertype:04X}"
    s += f" [{len(ev.payload)}B]"
    if ev.padded:
        s += " PAD"
    return s


@register
class EthernetDecodeNode:
    TYPE = "ethernet_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "tdp": Param("str", default="", doc="TD+ 通道名（空 = 第 1 通道）"),
        "tdm": Param("str", default="", doc="TD− 通道名（空 = 第 2 通道）"),
        "speed": Param("enum", default="10m", choices=("10m",),
                       doc="线速率；仅 10BASE-T（10 Mbit/s）。100BASE-TX"
                           "（4B/5B + MLT-3 三电平）及更高速率 unsupported，见 README"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        tdp = params["tdp"] or (names[0] if len(names) > 0 else "")
        tdm = params["tdm"] or (names[1] if len(names) > 1 else "")
        if not tdp or tdp not in names:
            raise ValueError(f"TD+ 通道 {tdp!r} 不存在；可用: {names}")
        if not tdm or tdm not in names:
            raise ValueError(f"TD− 通道 {tdm!r} 不存在；可用: {names}")
        if tdp == tdm:
            raise ValueError(f"TD+/TD− 须为两个不同通道，得到 {tdp!r} / {tdm!r}")

        events: list[EthernetEvent] = []
        for s, e in _envelope_runs(wave, tdp, tdm):
            if (e - s) < _MIN_RUN_BITS * _BIT_T:
                events.append(EthernetEvent(
                    "ethernet.warn", s, e, "过短差分信号段（毛刺/链路脉冲）",
                    errors=["code-violation"], ann_class="warn"))
                continue
            events.extend(_decode_run(wave, tdp, s, e))

        events.sort(key=lambda ev: (ev.t_start, ev.t_end))
        return {"out": events}


def _envelope_runs(wave: DigitalWave, tdp: str, tdm: str) -> list[tuple[float, float]]:
    """差分包络段列表：tdp XOR tdm == 1 的极大区间 [升, 降)。

    10BASE-T 发送期间差分恒非零、空闲双双为 0（模块 docstring），包络即帧界。
    """
    pt, pl = wave.edge_stream(tdp)
    mt, ml = wave.edge_stream(tdm)
    init_p = (wave.initial >> wave.bit_index(tdp)) & 1
    init_m = (wave.initial >> wave.bit_index(tdm)) & 1

    if pt.size or mt.size:
        t_all = np.concatenate((pt, mt))
        order = np.argsort(t_all, kind="stable")
        t_all = t_all[order]
        idx_p = np.searchsorted(pt, t_all, side="right") - 1
        idx_m = np.searchsorted(mt, t_all, side="right") - 1
        p_lvl = np.where(idx_p >= 0, pl[np.maximum(idx_p, 0)], init_p)
        m_lvl = np.where(idx_m >= 0, ml[np.maximum(idx_m, 0)], init_m)
        env = (p_lvl.astype(np.int8) ^ m_lvl.astype(np.int8))
    else:
        t_all = np.zeros(0, dtype=np.float64)
        env = np.zeros(0, dtype=np.int8)

    env0 = init_p ^ init_m
    trans = np.diff(np.concatenate((np.array([env0], dtype=np.int8), env)))
    rises = [float(t) for t in t_all[trans == 1]]
    falls = [float(t) for t in t_all[trans == -1]]
    if env0 == 1:                       # 采集起点已在包络内
        rises.insert(0, float(wave.t_start))
    if len(rises) > len(falls):         # 采集终点仍在包络内
        falls.append(float(wave.t_end))
    return list(zip(rises, falls))


def _decode_run(wave: DigitalWave, tdp: str, s: float, e: float) -> list[EthernetEvent]:
    """一个包络段 → 0/1 个 ethernet.frame（粘连多帧按 SFD 顺序切分）。"""
    pt, pl = wave.edge_stream(tdp)
    i0 = int(np.searchsorted(pt, s, side="right"))
    i1 = int(np.searchsorted(pt, e, side="left"))
    if i1 - i0 < 2:
        return [EthernetEvent("ethernet.warn", s, e, "包络段内极性跳变不足",
                              errors=["code-violation"], ann_class="warn")]
    et = pt[i0:i1]
    ea = pl[i0:i1]

    # ---- 半位时钟恢复：间隔 ∈ {T2, 2T2}，取 <1.5×min 的群体中值 ----
    gaps = np.diff(et)
    gmin = float(gaps.min())
    cands = gaps[gaps < 1.5 * gmin]
    t2 = float(np.median(cands)) if cands.size else gmin

    errors: list[str] = []

    def add_err(code: str) -> None:
        if code not in errors:
            errors.append(code)

    # ---- 逐位解码：以上一实测中间跳变重锚（ADR-005，不重采样）----
    # 期望中间跳变 = 上一实测跳变 + 2·T2（首位于包络起点 + T2），容差 ±0.5·T2；
    # 同值位对的边界跳变在 +1·T2 处，落在容差之外不会误吞。
    # 终止条件 = 该位的后半已放不进包络（expected + T2 > e + 容差）——
    # 位计数不依赖 duration/T2 全局相除，T2 估计的 ±0.1% 波动不会丢末位。
    bits: list[int] = []
    j = 0
    anchor = s
    while True:
        expected = anchor + (t2 if not bits else 2.0 * t2)
        if expected + t2 > e + 0.5 * t2:
            break                       # 位的后半出包络：本段位流完结
        while j < et.size and float(et[j]) < expected - 0.5 * t2:
            j += 1                      # 期望点之前的杂散沿：跳过
        if j >= et.size or float(et[j]) > expected + 0.5 * t2:
            add_err("code-violation")   # 中间跳变缺失：位网格失效，本段作废
            break
        bits.append(1 if int(ea[j]) == 1 else 0)  # IEEE 802.3：位中 低→高 = 1
        anchor = float(et[j])
        j += 1

    # ---- SFD 定界：首个相邻同值位对（前导码全程交替，SFD 末两位 1,1）----
    sfd_end = -1
    for k in range(1, min(len(bits), _SCAN_SFD_BITS)):
        if bits[k] == bits[k - 1]:
            sfd_end = k
            break
    if sfd_end < 0:
        add_err("preamble")             # 无 SFD：按整段数据兜底解读
        data_bits = bits
    else:
        data_bits = bits[sfd_end + 1:]

    # ---- LSB 先行装字节 ----
    if len(data_bits) % 8:
        add_err("alignment")            # 非整字节：位流与字节边界失配
    frame = bytearray()
    for b in range(len(data_bits) // 8):
        v = 0
        for k in range(8):
            v |= int(data_bits[8 * b + k]) << k
        frame.append(v)

    return [_parse_mac(s, e, frame, errors, add_err)]


def _parse_mac(s: float, e: float, frame: bytearray,
               errors: list[str], add_err) -> EthernetEvent:
    """MAC 帧字段解析（dst/src/Type-or-Length/VLAN/payload/FCS）。"""
    size = len(frame)
    ev = EthernetEvent("ethernet.frame", s, e, "", errors=list(errors),
                       ann_class="err" if errors else "data")
    ev.frame_len = size
    if size < _MIN_FRAME:
        add_err("runt")

    def u16(off: int) -> int:
        return (frame[off] << 8) | frame[off + 1]

    hdr_len = 14
    if size >= 14:
        ev.dst_mac = int.from_bytes(frame[0:6], "big")
        ev.src_mac = int.from_bytes(frame[6:12], "big")
        ev.t_or_l = u16(12)
        if ev.t_or_l >= 0x0600:
            ev.ethertype = ev.t_or_l
            if ev.t_or_l == 0x8100 and size >= 18:
                ev.vlan = True          # 仅单 tag：内层再遇 0x8100 属 q-in-q，不支持
                ev.vid = u16(14) & 0x0FFF
                ev.ethertype = u16(16)
                hdr_len = 18
        else:
            ev.llc = True
            ev.length = ev.t_or_l
    # 头部不完整（size < 14）时字段保持缺省，由 runt/对齐错误诚实呈现

    if size >= _MIN_FRAME:              # 完整结构：末 4 字节为 FCS
        wire_payload = frame[hdr_len:size - 4]
        max_frame = _MAX_VLAN_FRAME if ev.vlan else _MAX_FRAME
        if size > max_frame:
            add_err("giant")
        if size >= hdr_len + 4:
            want = int.from_bytes(frame[size - 4:size], "little")
            got = zlib.crc32(bytes(frame[:size - 4])) & 0xFFFFFFFF
            ev.fcs_ok = want == got
            if not ev.fcs_ok:
                add_err("fcs")
    else:                               # runt：结构不可信，剩余全算数据且不校验 FCS
        wire_payload = frame[hdr_len:] if size > hdr_len else bytearray()
        ev.fcs_ok = None

    ev.payload = list(wire_payload)
    if size >= _MIN_FRAME:
        if ev.llc:
            if ev.length > len(wire_payload):
                add_err("length")       # 声明长度超过实际收到（截断/坏帧）
            elif ev.length < len(wire_payload):
                ev.payload = list(wire_payload[:ev.length])
                ev.padded = True        # 声明长度之外的字节即填充
            else:
                ev.padded = ev.length < (_MIN_PAYLOAD - (4 if ev.vlan else 0))
        else:
            # EtherType 帧的填充在 L2 不可判定（负载恒 ≥46/tag 后 ≥42，不足即
            # 已落入 runt 分支）；原样携带，由上层按自身长度字段裁剪。
            ev.padded = len(wire_payload) < (_MIN_PAYLOAD - (4 if ev.vlan else 0))

    ev.errors = list(errors)
    ev.ann_class = "err" if errors else "data"
    ev.label = _label(ev)
    return ev
