"""IPv4 解码器（分层链节点，ADR-027；原理见同目录 README.md）。

上游契约：消费 ``ethernet.frame``（ethertype==0x0800）事件的 payload 字节，
一次一包解析 IPv4 头（RFC 791）。非本族事件（其他 kind / 其他 EtherType）
按分路语义**静默丢弃**——链式节点只消费匹配自己的上游事件。

- 头校验和 = 首 16 位字反码和取反（含头与选项）；不符 → ``errors=["ip_checksum"]``，
  字段照常解出、解码不中断（ADR-004）。
- version ≠ 4 → ``errors=["unsupported_version"]``，负载原样携带不臆测解析。
- total_len > 实收 → ``errors=["truncated"]``（截断/捕获不完整）；total_len 声明
  之外的字节（以太网填充）剔除并记 ``padded``。
- 分片（MF / frag_offset）**如实报告、不重组**（README 声明）；选项只记
  ``options_len`` 不逐项解析。
"""

from __future__ import annotations

from typing import Any

from .events import Ipv4Event
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"unsupported_version", "ip_checksum", "truncated", "length"})

_MIN_HDR = 20        # 固定头 20 字节
_MAX_HDR = 60        # IHL=15 → 60 字节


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


def internet_checksum(data: bytes) -> int:
    """头部校验和 = 反码和取反（编码器/解码器共用本目录实现）。"""
    return (~fold16(data)) & 0xFFFF


def _dotted(b: bytes) -> str:
    return ".".join(str(x) for x in b)


@register
class Ipv4DecodeNode:
    TYPE = "ipv4_decode"
    INPUTS = {"in": "events"}
    OUTPUTS = {"out": "events"}
    PARAMS = {}

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        out: list[Ipv4Event] = []
        for ev in inputs["in"]:
            # 分路语义（ADR-027）：只消费本链上游的 IPv4 承载帧，其余丢弃
            if ev.kind != "ethernet.frame":
                continue
            if getattr(ev, "ethertype", 0) != 0x0800:
                continue
            data = bytes(getattr(ev, "payload", ()) or ())
            out.append(_parse(ev.t_start, ev.t_end, data))
        return {"out": out}


def _parse(s: float, e: float, data: bytes) -> Ipv4Event:
    ev = Ipv4Event("ipv4.packet", s, e, "")
    errors: list[str] = []

    # ---- 固定头（含可选逐字段防御性解析：短包字段保持缺省，不臆测）----
    if len(data) >= 1:
        ev.version = data[0] >> 4
        ev.ihl = data[0] & 0x0F
    if len(data) >= 2:
        ev.dscp = data[1] >> 2
        ev.ecn = data[1] & 0x03
    if len(data) >= _MIN_HDR:
        ev.total_len = (data[2] << 8) | data[3]
        ev.ident = (data[4] << 8) | data[5]
        ev.df = bool(data[6] & 0x40)
        ev.mf = bool(data[6] & 0x20)
        ev.frag_offset = ((data[6] & 0x1F) << 8 | data[7]) * 8
        ev.ttl = data[8]
        ev.protocol = data[9]
        ev.checksum = (data[10] << 8) | data[11]
        ev.src = _dotted(data[12:16])
        ev.dst = _dotted(data[16:20])

    if ev.version != 4 and len(data) >= 1:
        # 非本版本：诚实报错，负载原样携带（不按 v4 结构臆测解析）
        errors.append("unsupported_version")
        ev.payload = list(data)
        ev.checksum_ok = None
    elif len(data) < _MIN_HDR:
        errors.append("truncated")       # 连固定头都不完整
        ev.payload = list(data)
        ev.checksum_ok = None
    elif ev.ihl < 5 or len(data) < ev.ihl * 4:
        if ev.ihl < 5:
            errors.append("length")      # IHL < 5 头长非法
        else:
            errors.append("truncated")   # 头部（含选项）声明越出实收
        ev.payload = list(data[_MIN_HDR:])
        ev.checksum_ok = None
    else:
        hlen = ev.ihl * 4
        ev.options_len = hlen - _MIN_HDR
        # 头校验和：头域反码和应凑满 0xFFFF（ADR-004：错误即字段，解码不中断）
        ev.checksum_ok = fold16(data[:hlen]) == 0xFFFF
        if not ev.checksum_ok:
            errors.append("ip_checksum")
        avail = data[hlen:]
        want = ev.total_len - hlen
        if ev.total_len < hlen:
            errors.append("length")      # 声明总长小于头长
            ev.payload = list(avail)     # 实收字节照常携带
        elif want > len(avail):
            errors.append("truncated")   # total_len 越出实收：截断
            ev.payload = list(avail)
        else:
            ev.payload = list(avail[:want])
            ev.padded = len(avail) > want  # 声明之外的字节 = 以太网填充，已剔除

    ev.errors = errors
    ev.ann_class = "err" if errors else "data"
    ev.label = _label(ev)
    return ev


def _label(ev: Ipv4Event) -> str:
    s = f"{ev.src or '?'} > {ev.dst or '?'} proto={ev.protocol}"
    if ev.total_len:
        s += f" len={ev.total_len}"
    flags = []
    if ev.df:
        flags.append("DF")
    if ev.mf:
        flags.append("MF" + (f"+{ev.frag_offset}" if ev.frag_offset else ""))
    elif ev.frag_offset:
        flags.append(f"FO+{ev.frag_offset}")
    if flags:
        s += " " + ",".join(flags)
    if ev.options_len:
        s += f" opt={ev.options_len}"
    s += f" [{len(ev.payload)}B]"
    return s
