"""UDP 解码器（分层链节点，ADR-027；原理见同目录 README.md）。

上游契约：消费 ``ipv4.packet``（protocol==17）事件的 payload 字节，解析 UDP
头（RFC 768）。非本族事件（其他 kind / protocol≠17）按分路语义**静默丢弃**。

- 校验和 0x0000 = 发送方未计算 → 不校验（``checksum_ok=None``，无错误）；
  非零且不符 → ``errors=["udp_checksum"]``，字段照常解出、解码不中断
  （ADR-004）。校验和按**实际收到字节**验证（README 长度语义一节）。
- 声明 length ≠ 8 + 实收 → ``errors=["length"]``；声明长度之外的字节按
  上游填充剔除并记 ``padded``。
"""

from __future__ import annotations

from typing import Any

from .events import UdpEvent
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"udp_checksum", "length", "truncated"})

_HDR = 8              # 固定头 8 字节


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


def pseudo_fold(src: str, dst: str, protocol: int, datagram: bytes) -> int:
    """伪头 + 数据报（校验和域原样）的反码和；== 0xFFFF 即校验通过。"""
    pseudo = (_dotted_bytes(src) + _dotted_bytes(dst)
              + bytes((0, protocol & 0xFF)) + len(datagram).to_bytes(2, "big"))
    return fold16(pseudo + datagram)


def pseudo_checksum(src: str, dst: str, protocol: int, datagram: bytes) -> int:
    """按校验和域 = 0 重算的伪头校验和（编码端用：返回值即应写入的字段）。

    RFC 768 规则：伪头校验和禁用 0x0000 值——全 0 结果回写 0xFFFF。
    （解码端验证用 pseudo_fold，不经 0→0xFFFF 回写。）
    """
    csum = (~pseudo_fold(src, dst, protocol, datagram)) & 0xFFFF
    return csum if csum else 0xFFFF


@register
class UdpDecodeNode:
    TYPE = "udp_decode"
    INPUTS = {"in": "events"}
    OUTPUTS = {"out": "events"}
    PARAMS = {}

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        out: list[UdpEvent] = []
        for ev in inputs["in"]:
            # 分路语义（ADR-027）：只消费本链上游的 UDP 承载包，其余丢弃
            if ev.kind != "ipv4.packet":
                continue
            if getattr(ev, "protocol", 0) != 17:
                continue
            data = bytes(getattr(ev, "payload", ()) or ())
            out.append(_parse(ev.t_start, ev.t_end, data,
                              getattr(ev, "src", ""), getattr(ev, "dst", "")))
        return {"out": out}


def _parse(s: float, e: float, data: bytes, src: str, dst: str) -> UdpEvent:
    ev = UdpEvent("udp.datagram", s, e, "")
    errors: list[str] = []

    if len(data) >= _HDR:
        ev.sport = (data[0] << 8) | data[1]
        ev.dport = (data[2] << 8) | data[3]
        ev.length = (data[4] << 8) | data[5]
        ev.checksum = (data[6] << 8) | data[7]

    if len(data) < _HDR:
        errors.append("truncated")              # 固定头不完整
        ev.payload = list(data)
    else:
        received = data[_HDR:]
        declared = ev.length - _HDR
        if ev.length < _HDR:
            errors.append("length")             # 声明总长小于头长
            ev.payload = list(received)
        elif declared > len(received):
            errors.append("length")             # 声明越出实收：截断/坏长度字段
            ev.payload = list(received)
        else:
            ev.payload = list(received[:declared])
            ev.padded = len(received) > declared  # 声明之外的字节 = 上游填充，已剔除

        if ev.checksum == 0:
            ev.checksum_ok = None               # 发送方未计算：不校验（README）
        elif src and dst:
            # 校验和按实际收到字节验证（声明长度不一致只报 length，见 README；
            # 长度值参与伪头——坏长度声明会连带校验和判负，与真实收端行为一致）
            ev.checksum_ok = pseudo_fold(src, dst, 17, data) == 0xFFFF
            if not ev.checksum_ok:
                errors.append("udp_checksum")
        else:
            ev.checksum_ok = None               # 上游未提供地址：无法构成伪头

    ev.errors = errors
    ev.ann_class = "err" if errors else "data"
    ev.label = _label(ev)
    return ev


def _label(ev: UdpEvent) -> str:
    s = f"{ev.sport} > {ev.dport}"
    if ev.length:
        s += f" len={ev.length}"
    if ev.checksum == 0:
        s += " csum=none"
    s += f" [{len(ev.payload)}B]"
    return s
