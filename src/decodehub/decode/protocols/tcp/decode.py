"""TCP 解码器（分层链节点，ADR-027；原理见同目录 README.md）。

上游契约：消费 ``ipv4.packet``（protocol==6）事件的 payload 字节，解析 TCP
头（RFC 9293）。非本族事件（其他 kind / protocol≠6）按分路语义**静默丢弃**。

- 校验和含**伪头**（src/dst/协议号/段长，取自上游 ipv4.packet 事件字段）；
  不符 → ``errors=["tcp_checksum"]``，字段照常解出、解码不中断（ADR-004）。
- 分段 < 20B（固定头放不下）→ ``errors=["truncated"]``；
  data_offset < 5 或越出实收 → ``errors=["length"] / ["truncated"]``。
- 流汇总 ``tcp.flow``：按 (src,sport,dst,dport) 方向四元组聚合——段数/
  payload 字节数/SYN/FIN/RST 出现过与否/seq 回退（疑似重传）计数；
  ``flows=False`` 可关闭。选项只记 ``options_len`` 不逐项解析。
"""

from __future__ import annotations

from typing import Any

from .events import TcpEvent, TcpFlowEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"tcp_checksum", "truncated", "length"})

_MIN_HDR = 20          # 固定头 20 字节
_FLAG_BITS = (("F", 0x01), ("S", 0x02), ("R", 0x04), ("P", 0x08),
              ("A", 0x10), ("U", 0x20), ("E", 0x40), ("C", 0x80))


def fold16(data: bytes) -> int:
    """字节串 16 位字反码和（末尾奇数字节补 0）；校验和域先按 0 参与。"""
    total = 0
    for i in range(0, len(data) - 1, 2):
        total += (data[i] << 8) | data[i + 1]
    if len(data) % 2:
        total += data[-1] << 8
    while total > 0xFFFF:
        total = (total & 0xFFFF) + (total >> 16)
    return total


def _dotted_bytes(text: str) -> bytes:
    try:
        parts = [int(p) for p in text.strip().split(".")]
    except ValueError:
        return b""
    if len(parts) != 4 or any(not 0 <= p <= 255 for p in parts):
        return b""
    return bytes(parts)


def pseudo_checksum(src: str, dst: str, protocol: int, seg: bytes) -> int:
    """按校验和域 = 0 重算的伪头校验和（编码器/解码器共用本目录实现）。

    编码端：返回值即应写入的校验和字段；解码端：对校验和域原样的整段重算，
    结果 == 0 即校验通过（反码和凑满 0xFFFF 的等价形式）。
    """
    pseudo = (_dotted_bytes(src) + _dotted_bytes(dst)
              + bytes((0, protocol & 0xFF)) + len(seg).to_bytes(2, "big"))
    return (~fold16(pseudo + seg)) & 0xFFFF


def flags_str(flags: int) -> str:
    return "".join(ch for ch, bit in _FLAG_BITS if flags & bit)


@register
class TcpDecodeNode:
    TYPE = "tcp_decode"
    INPUTS = {"in": "events"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "flows": Param("bool", default=True,
                       doc="是否输出 tcp.flow 流汇总事件（按 (src,sport,dst,dport) "
                           "方向四元组聚合：段数/字节数/SYN-FIN-RST/seq 回退计数）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        pairs: list[tuple[str, str, TcpEvent]] = []
        for ev in inputs["in"]:
            # 分路语义（ADR-027）：只消费本链上游的 TCP 承载包，其余丢弃
            if ev.kind != "ipv4.packet":
                continue
            if getattr(ev, "protocol", 0) != 6:
                continue
            data = bytes(getattr(ev, "payload", ()) or ())
            src = getattr(ev, "src", "")
            dst = getattr(ev, "dst", "")
            pairs.append((src, dst, _parse(ev.t_start, ev.t_end, data, src, dst)))

        out: list = [seg for _s, _d, seg in pairs]
        if params.get("flows") and pairs:
            out.extend(_flows(pairs))
        out.sort(key=lambda e: (e.t_start, e.t_end))   # 全局时间有序（Saleae 不变量）
        return {"out": out}


def _parse(s: float, e: float, data: bytes, src: str, dst: str) -> TcpEvent:
    ev = TcpEvent("tcp.segment", s, e, "")
    errors: list[str] = []

    if len(data) >= _MIN_HDR:
        ev.sport = (data[0] << 8) | data[1]
        ev.dport = (data[2] << 8) | data[3]
        ev.seq = int.from_bytes(data[4:8], "big")
        ev.ack = int.from_bytes(data[8:12], "big")
        ev.data_offset = data[12] >> 4
        ev.flags = data[13]                     # 经典 8 标志（byte12 低 3 位 NS/保留不解析）
        ev.window = (data[14] << 8) | data[15]
        ev.checksum = (data[16] << 8) | data[17]
        ev.urgent = (data[18] << 8) | data[19]

    if len(data) < _MIN_HDR:
        errors.append("truncated")              # 固定头不完整
        ev.payload = list(data)
        ev.checksum_ok = None
    elif ev.data_offset < 5:
        errors.append("length")                 # 数据偏移非法
        ev.payload = list(data[_MIN_HDR:])
        ev.checksum_ok = None
    else:
        hlen = ev.data_offset * 4
        if hlen > len(data):
            errors.append("truncated")          # 头长（含选项）越出实收
            ev.options_len = max(0, len(data) - _MIN_HDR)
            ev.checksum_ok = None
        elif not src or not dst:
            ev.options_len = hlen - _MIN_HDR
            ev.payload = list(data[hlen:])
            ev.checksum_ok = None               # 上游未提供地址：无法构成伪头
        else:
            ev.options_len = hlen - _MIN_HDR
            ev.payload = list(data[hlen:])
            # 伪头校验和（ADR-004：错误即字段，解码不中断）：
            # 伪头 + 全段（校验和域原样）反码和应凑满 0xFFFF，等价于按 0 域
            # 重算的校验和 == 0
            ev.checksum_ok = pseudo_checksum(src, dst, 6, data) == 0
            if not ev.checksum_ok:
                errors.append("tcp_checksum")

    ev.errors = errors
    ev.ann_class = "err" if errors else "data"
    ev.label = _label(ev)
    return ev


def _label(ev: TcpEvent) -> str:
    s = f"{ev.sport} > {ev.dport} [{flags_str(ev.flags)}] seq={ev.seq}"
    if ev.flags & 0x10:
        s += f" ack={ev.ack}"
    s += f" win={ev.window} [{len(ev.payload)}B]"
    return s


def _flows(pairs: list[tuple[str, str, TcpEvent]]) -> list[TcpFlowEvent]:
    """按 (src, sport, dst, dport) 方向四元组聚合的流汇总（i2c.transfer 先例）。"""
    order: dict[tuple[str, int, str, int], int] = {}
    flows: list[TcpFlowEvent] = []
    max_seq: list[dict] = []                     # 各流 seq 簿记（run 局部，非全局状态）
    for src, dst, seg in pairs:
        key = (src, seg.sport, dst, seg.dport)
        if key not in order:
            fl = TcpFlowEvent("tcp.flow", seg.t_start, seg.t_end, "",
                              src=src, sport=seg.sport, dst=dst, dport=seg.dport)
            order[key] = len(flows)
            flows.append(fl)
            max_seq.append(seg.seq)
        fl = flows[order[key]]
        fl.t_start = min(fl.t_start, seg.t_start)
        fl.t_end = max(fl.t_end, seg.t_end)
        fl.segments += 1
        fl.bytes_total += len(seg.payload)
        fl.syn |= bool(seg.flags & 0x02)
        fl.fin |= bool(seg.flags & 0x01)
        fl.rst |= bool(seg.flags & 0x04)
        if seg.seq < max_seq[order[key]]:        # 流内 seq 回退 = 疑似重传/乱序
            fl.retransmits += 1
        max_seq[order[key]] = max(max_seq[order[key]], seg.seq)
    for fl in flows:
        fl.label = (f"{fl.src}:{fl.sport} > {fl.dst}:{fl.dport}"
                    f" n={fl.segments} {fl.bytes_total}B"
                    + (f" RT={fl.retransmits}" if fl.retransmits else ""))
    return flows
