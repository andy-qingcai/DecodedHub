"""IPv4 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

产出 IPv4 包**字节串**（不是波形——本协议是纯事件消费者，线上载体由上游
``encode_ethernet`` 组帧：``encode_ethernet([(dst, src, 0x0800, encode_ipv4(p))])``）。
头校验和按 RFC 791 正确计算，并暴露注入参数制造坏样本。
"""

from __future__ import annotations

import struct

from .decode import internet_checksum


def _ip4_bytes(v, what: str) -> bytes:
    """点分字符串 / 4 字节序列 / 32 位 int → 4 字节大端。"""
    if isinstance(v, str):
        parts = v.strip().split(".")
        if len(parts) != 4:
            raise ValueError(f"{what} 须为点分十进制: {v!r}")
        try:
            nums = [int(p) for p in parts]
        except ValueError:
            raise ValueError(f"{what} 须为点分十进制: {v!r}") from None
        if any(not 0 <= n <= 255 for n in nums):
            raise ValueError(f"{what} 字节越界: {v!r}")
        return bytes(nums)
    if isinstance(v, int):
        if not 0 <= v < (1 << 32):
            raise ValueError(f"{what} 整数超 32 位: {v!r}")
        return v.to_bytes(4, "big")
    b = bytes(v)
    if len(b) != 4:
        raise ValueError(f"{what} 须为 4 字节，得 {len(b)}")
    return b


def encode_one_ipv4(packet) -> bytes:
    """单个 IPv4 包描述 → 字节串。

    tuple 形式 ``(src, dst, protocol, payload)``；dict 形式在其上加可选键：
    ``ident=0 / ttl=64 / dscp=0 / ecn=0 / df=False / mf=False /
    frag_offset=0（字节，须 8 的倍数）/ options=b""（须 4 的倍数、≤40B）/
    checksum_error=False / total_len=None（覆盖声明总长，制造截断/填充样本）。
    """
    if isinstance(packet, dict):
        d = packet
        keys = ("src", "dst", "protocol", "payload")
        if any(k not in d for k in keys):
            raise ValueError(f"dict 包缺少必需键 {keys}: {sorted(d)}")
        src, dst, protocol, payload = (d[k] for k in keys)
    elif isinstance(packet, (tuple, list)):
        if len(packet) != 4:
            raise ValueError(f"tuple 包须为 (src, dst, protocol, payload)，得 {len(packet)} 元")
        src, dst, protocol, payload = packet
        d = {}
    else:
        raise ValueError(f"不认识的包描述: {packet!r}")

    protocol = int(protocol)
    if not 0 <= protocol <= 0xFF:
        raise ValueError(f"protocol 超出 8 位: {protocol}")
    payload = bytes(payload)
    opts = bytes(d.get("options", b"") or b"")
    if len(opts) % 4:
        raise ValueError(f"options 须为 4 的倍数，得 {len(opts)}B")
    if len(opts) > 40:
        raise ValueError(f"options 最多 40B（IHL=15），得 {len(opts)}B")
    frag = int(d.get("frag_offset", 0) or 0)
    if frag % 8:
        raise ValueError(f"frag_offset 须为 8 的倍数（字节），得 {frag}")

    ihl = 5 + len(opts) // 4
    total_len = 20 + len(opts) + len(payload)
    override = d.get("total_len")
    if override is not None:
        total_len = int(override)
    flags_frag = ((1 if d.get("df") else 0) << 14) | ((1 if d.get("mf") else 0) << 13) \
        | (frag // 8)
    hdr = struct.pack(
        ">BBHHHBBH4s4s",
        (4 << 4) | ihl,
        ((int(d.get("dscp", 0) or 0) & 0x3F) << 2) | (int(d.get("ecn", 0) or 0) & 0x03),
        total_len,
        int(d.get("ident", 0) or 0) & 0xFFFF,
        flags_frag & 0xFFFF,
        int(d.get("ttl", 64) or 0) & 0xFF,
        protocol,
        0,                                   # 校验和域先按 0 参与计算
        _ip4_bytes(src, "src"),
        _ip4_bytes(dst, "dst"),
    ) + opts
    csum = internet_checksum(hdr)
    if d.get("checksum_error"):
        csum ^= 0xFFFF
    return hdr[:10] + struct.pack(">H", csum) + hdr[12:] + payload


def encode_ipv4(packets):
    """IPv4 包描述 → 字节串；list 输入 → list[bytes]（一包一段）。

    单包描述 = dict 或 4 元组 ``(src, dst, protocol, payload)``。
    校验和恒正确计算；``checksum_error``（坏头校验和）、``mf/frag_offset``（分片）、
    ``protocol=1``（未知/未分路协议号）、``total_len`` 覆盖（截断/填充）即错误
    注入参数——翻转即得对应缺陷样本。
    """
    if isinstance(packets, (dict, tuple)):
        return encode_one_ipv4(packets)
    return [encode_one_ipv4(p) for p in packets]
