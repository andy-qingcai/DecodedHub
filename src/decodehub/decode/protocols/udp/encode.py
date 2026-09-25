"""UDP 合成编码器（往返测试的编码方向；原理见同目录 README.md）。

产出 UDP 数据报**字节串**（不是波形——本协议是纯事件消费者，线上载体由
上游 ``encode_ipv4``/``encode_ethernet`` 组包组帧）。校验和含伪头、按
RFC 768 正确计算（禁用 0x0000 值，全 0 结果回写 0xFFFF）；暴露注入参数。
"""

from __future__ import annotations

from .decode import pseudo_checksum


def encode_one_udp(datagram: dict, *, src: str, dst: str) -> bytes:
    """单个 UDP 数据报描述（dict）→ 字节串。

    必需键 ``sport / dport``；可选 ``payload=b"" / checksum_zero=False
    （发送方未计算，写 0x0000）/ checksum_error=False / length_delta=0
    （声明长度偏移，制造坏长度样本）``。伪头校验和按 (src, dst,
    protocol=17) 正确计算。
    """
    if not isinstance(datagram, dict):
        raise ValueError(f"数据报描述须为 dict，得 {datagram!r}")
    missing = {"sport", "dport"} - set(datagram)
    if missing:
        raise ValueError(f"数据报描述缺少必需键 {sorted(missing)}: {sorted(datagram)}")
    sport, dport = int(datagram["sport"]), int(datagram["dport"])
    for name, v in (("sport", sport), ("dport", dport)):
        if not 0 <= v <= 0xFFFF:
            raise ValueError(f"{name} 超出 16 位: {v}")
    payload = bytes(datagram.get("payload", b"") or b"")

    declared_len = _hdr_len(8 + len(payload), datagram)
    hdr = (sport.to_bytes(2, "big") + dport.to_bytes(2, "big")
           + declared_len.to_bytes(2, "big")
           + b"\x00\x00")                                # 校验和域先按 0 参与
    if datagram.get("checksum_zero"):
        csum = 0                                         # RFC 768：0x0000 = 未计算
    else:
        # 校验和按「写入的声明长度」所在数据报计算（length_delta=0 时与实际一致；
        # 注入坏长度时按实际字节计算——与真实发送方行为一致）
        real_len_hdr = hdr[:4] + (8 + len(payload)).to_bytes(2, "big") + hdr[6:]
        csum = pseudo_checksum(src, dst, 17, real_len_hdr + payload)
        if datagram.get("checksum_error"):
            csum ^= 0xFFFF
    return hdr[:6] + csum.to_bytes(2, "big") + hdr[8:] + payload


def _hdr_len(real: int, datagram: dict) -> int:
    delta = int(datagram.get("length_delta", 0) or 0)
    v = real + delta
    if not 0 <= v <= 0xFFFF:
        raise ValueError(f"声明长度越界: {v}")
    return v


def encode_udp(datagrams, *, src: str, dst: str):
    """UDP 数据报描述 → 字节串；list 输入 → list[bytes]（一报一段）。

    ``src`` / ``dst``（点分十进制）为该批数据报共用的伪头地址。注入参数：
    ``checksum_zero``（0x0000 未计算）、``checksum_error``（坏校验和）、
    ``length_delta``（坏长度声明 → 解码端 length 错误）。
    """
    if isinstance(datagrams, dict):
        return encode_one_udp(datagrams, src=src, dst=dst)
    return [encode_one_udp(d, src=src, dst=dst) for d in datagrams]
