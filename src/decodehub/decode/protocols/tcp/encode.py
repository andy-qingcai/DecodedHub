"""TCP 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

产出 TCP 段**字节串**（不是波形——本协议是纯事件消费者，线上载体由上游
``encode_ipv4``/``encode_ethernet`` 组包组帧）。校验和含伪头、按 RFC 9293
正确计算；同一次调用共享一个 src/dst 方向，暴露 ``checksum_error`` 注入。
"""

from __future__ import annotations

from .decode import pseudo_checksum

_FLAG_OF = {"F": 0x01, "S": 0x02, "R": 0x04, "P": 0x08,
            "A": 0x10, "U": 0x20, "E": 0x40, "C": 0x80}


def parse_flags(v) -> int:
    """标志集：可读字符串（如 "SA"/"PA"）或整型位集 → 8 位。"""
    if isinstance(v, int):
        if not 0 <= v <= 0xFF:
            raise ValueError(f"flags 超出 8 位: {v}")
        return v
    bits = 0
    for ch in str(v).upper():
        if ch not in _FLAG_OF:
            raise ValueError(f"未知标志字符 {ch!r}（可用 {''.join(_FLAG_OF)} 或整型位集）")
        bits |= _FLAG_OF[ch]
    return bits


def encode_one_tcp(segment: dict, *, src: str, dst: str) -> bytes:
    """单个 TCP 段描述（dict）→ 字节串。

    必需键 ``sport / dport``；可选 ``seq=0 / ack=0 / flags="" / window=65535 /
    urgent=0 / options=b""（须 4 的倍数、≤40B）/ payload=b"" /
    checksum_error=False``。伪头校验和按 (src, dst, protocol=6) 正确计算。
    """
    if not isinstance(segment, dict):
        raise ValueError(f"段描述须为 dict，得 {segment!r}")
    missing = {"sport", "dport"} - set(segment)
    if missing:
        raise ValueError(f"段描述缺少必需键 {sorted(missing)}: {sorted(segment)}")
    sport, dport = int(segment["sport"]), int(segment["dport"])
    for name, v in (("sport", sport), ("dport", dport)):
        if not 0 <= v <= 0xFFFF:
            raise ValueError(f"{name} 超出 16 位: {v}")
    opts = bytes(segment.get("options", b"") or b"")
    if len(opts) % 4:
        raise ValueError(f"options 须为 4 的倍数，得 {len(opts)}B")
    if len(opts) > 40:
        raise ValueError(f"options 最多 40B（data_offset=15），得 {len(opts)}B")
    payload = bytes(segment.get("payload", b"") or b"")
    flags = parse_flags(segment.get("flags", 0))
    for name, v, hi in (("seq", segment.get("seq", 0), 0xFFFFFFFF),
                        ("ack", segment.get("ack", 0), 0xFFFFFFFF),
                        ("window", segment.get("window", 65535), 0xFFFF),
                        ("urgent", segment.get("urgent", 0), 0xFFFF)):
        v = int(v)
        if not 0 <= v <= hi:
            raise ValueError(f"{name} 超出 {hi:#x}: {v}")
    data_offset = 5 + len(opts) // 4

    hdr = (sport.to_bytes(2, "big") + dport.to_bytes(2, "big")
           + int(segment.get("seq", 0)).to_bytes(4, "big")
           + int(segment.get("ack", 0)).to_bytes(4, "big")
           + bytes((data_offset << 4, flags))
           + int(segment.get("window", 65535)).to_bytes(2, "big")
           + b"\x00\x00"                                   # 校验和域先按 0 参与
           + int(segment.get("urgent", 0)).to_bytes(2, "big")) + opts
    csum = pseudo_checksum(src, dst, 6, hdr + payload)
    if segment.get("checksum_error"):
        csum ^= 0xFFFF
    return hdr[:16] + csum.to_bytes(2, "big") + hdr[18:] + payload


def encode_tcp(segments, *, src: str, dst: str):
    """TCP 段描述 → 字节串；list 输入 → list[bytes]（一段一段）。

    ``src`` / ``dst``（点分十进制）为该批段共用的伪头地址（单向批量；
    反向段再调一次即可）。``checksum_error`` 即坏校验和注入参数。
    """
    if isinstance(segments, dict):
        return encode_one_tcp(segments, src=src, dst=dst)
    return [encode_one_tcp(seg, src=src, dst=dst) for seg in segments]
