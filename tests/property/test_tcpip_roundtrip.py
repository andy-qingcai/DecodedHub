"""TCP/IP 三目录字节层往返属性测试（矩阵 IP/TC/UD，docs/60-testing.md）。

覆盖 ipv4 / tcp / udp 的 ``decode(encode(x)) == x``：随机 payload（掺边界
字节）、边界地址（0.0.0.0/255.255.255.255）与端口（0/65535）、u32 序号边界、
IP 与 TCP options 边界、校验和/长度/分片错误注入。分层链节点以**合成上游
事件**喂入（真实上游事件契约的最小重现；图路径全链见
tests/integration/test_tcpip_chain.py）。
"""

from __future__ import annotations

import random

import pytest

from decodehub.decode.protocols.ethernet.events import EthernetEvent
from decodehub.decode.protocols.ipv4.decode import Ipv4DecodeNode
from decodehub.decode.protocols.ipv4.encode import encode_ipv4
from decodehub.decode.protocols.ipv4.events import Ipv4Event
from decodehub.decode.protocols.tcp.decode import TcpDecodeNode, flags_str
from decodehub.decode.protocols.tcp.encode import encode_tcp
from decodehub.decode.protocols.tcp.events import TcpEvent
from decodehub.decode.protocols.udp.decode import UdpDecodeNode
from decodehub.decode.protocols.udp.encode import encode_udp
from decodehub.decode.protocols.udp.events import UdpEvent

# ------------------------------------------------------------ 上游事件合成 ---


def run_ipv4(blobs) -> list[Ipv4Event]:
    """IP 包字节 → 合成 ethernet.frame(0x0800) → 解码（每包独立时间片）。"""
    events = [EthernetEvent("ethernet.frame", i * 1e-4, (i + 1) * 1e-4, "f",
                            ethertype=0x0800, payload=list(b))
              for i, b in enumerate(blobs)]
    return Ipv4DecodeNode().run({"in": events}, {})["out"]


def run_tcp(blobs, *, src="10.0.0.1", dst="10.0.0.2", flows=False) -> list[TcpEvent]:
    """TCP 段字节 → 合成 ipv4.packet(protocol=6) → 解码。"""
    events = [Ipv4Event("ipv4.packet", i * 1e-4, (i + 1) * 1e-4, "p",
                        protocol=6, src=src, dst=dst, payload=list(b))
              for i, b in enumerate(blobs)]
    return TcpDecodeNode().run({"in": events}, {"flows": flows})["out"]


def run_udp(blobs, *, src="10.0.0.1", dst="10.0.0.2") -> list[UdpEvent]:
    """UDP 数据报字节 → 合成 ipv4.packet(protocol=17) → 解码。"""
    events = [Ipv4Event("ipv4.packet", i * 1e-4, (i + 1) * 1e-4, "d",
                        protocol=17, src=src, dst=dst, payload=list(b))
              for i, b in enumerate(blobs)]
    return UdpDecodeNode().run({"in": events}, {})["out"]


def _payload(rng: random.Random, n: int) -> bytes:
    pools = (lambda: rng.getrandbits(8), lambda: 0x00, lambda: 0xFF,
             lambda: 0x55, lambda: 0xAA)
    return bytes(pools[rng.randrange(len(pools))]() for _ in range(n))


_ADDRS = ("0.0.0.0", "255.255.255.255", "127.0.0.1", "10.0.0.1", "192.168.255.254")
_PROTOS = (6, 17, 1, 47, 89)


# ---------------------------------------------------------------- IPv4 ---


def test_ip_random_matrix_roundtrip():
    """矩阵 IP1：随机矩阵 ×3 种子——地址（含 0.0.0.0/255.255.255.255）× 协议号 ×
    随机负载 0..1400B（掺边界字节）× ttl/dscp/ecn/ident × DF × 选项。"""
    for seed in (1, 2, 3):
        rng = random.Random(seed)
        specs = []
        for _ in range(40):
            opts = b"" if rng.random() < 0.7 else _payload(rng, rng.randrange(1, 11) * 4)
            specs.append({
                "src": rng.choice(_ADDRS),
                "dst": rng.choice(_ADDRS),
                "protocol": rng.choice(_PROTOS),
                "payload": _payload(rng, rng.choice([0, 1, 7, 20, rng.randint(0, 1400)])),
                "ttl": rng.choice([0, 1, 64, 255]),
                "dscp": rng.getrandbits(6), "ecn": rng.getrandbits(2),
                "ident": rng.getrandbits(16), "df": rng.random() < 0.5,
                "options": opts,
            })
        blobs = encode_ipv4(specs)
        out = run_ipv4(blobs)
        assert len(out) == len(specs)
        for spec, ev in zip(specs, out):
            ev.to_dict()                                   # schema 校验
            assert ev.errors == [] and ev.checksum_ok is True
            assert (ev.src, ev.dst) == (spec["src"], spec["dst"])
            assert ev.version == 4 and ev.ihl == 5 + len(spec["options"]) // 4
            assert ev.protocol == spec["protocol"] and ev.ttl == spec["ttl"]
            assert ev.dscp == spec["dscp"] and ev.ecn == spec["ecn"]
            assert ev.ident == spec["ident"] and ev.df is spec["df"]
            assert ev.options_len == len(spec["options"])
            assert ev.total_len == 20 + len(spec["options"]) + len(spec["payload"])
            assert bytes(ev.payload) == spec["payload"]     # 字节层零误差


def test_ip_boundary_addresses_and_frag_offset():
    """矩阵 IP2：边界地址 0.0.0.0/255.255.255.255 全交叉 × frag_offset 边界
    （0 / 8 / 65528 = 线上 0x1FFF 满档，字节单位）。"""
    blobs = [encode_ipv4({"src": s, "dst": d, "protocol": 6, "payload": b"x",
                          "frag_offset": off})
             for s in _ADDRS for d in _ADDRS for off in (0, 8, 65528)]
    out = run_ipv4(blobs)
    assert len(out) == len(blobs)
    for ev in out:
        ev.to_dict()
        assert ev.checksum_ok and not ev.errors
    assert out[-1].frag_offset == 65528              # 线上 0x1FFF 满档还原


def test_ip_fragment_fields_reported():
    """矩阵 IP3：分片如实报告不重组——MF/frag_offset（字节）零误差。"""
    ev = run_ipv4([encode_ipv4({"src": "1.2.3.4", "dst": "5.6.7.8", "protocol": 17,
                                "payload": b"tail", "mf": True, "frag_offset": 8192,
                                "ident": 0xBEEF})])[0]
    assert ev.mf and ev.frag_offset == 8192 and ev.ident == 0xBEEF
    assert bytes(ev.payload) == b"tail" and not ev.errors


def test_ip_checksum_error_injection():
    """矩阵 IP4：checksum_error 注入 → ip_checksum 错误字段，字段照常解出不断流。"""
    blobs = encode_ipv4([
        {"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 6, "payload": b"good"},
        {"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 6, "payload": b"bad",
         "checksum_error": True},
        {"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 6, "payload": b"again"},
    ])
    out = run_ipv4(blobs)
    assert [bytes(e.payload) for e in out] == [b"good", b"bad", b"again"]  # 不中断
    assert out[0].errors == [] and out[1].errors == ["ip_checksum"]
    assert out[1].checksum_ok is False and out[2].errors == []


def test_ip_total_len_padding_and_truncation():
    """矩阵 IP5：total_len 声明语义——padding 剔除记 padded；越出实收记 truncated；
    声明 < 头长记 length。真实截断（字节缺失）连带校验和判负，两错误并存。"""
    good = encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 17,
                        "payload": b"data"})
    padded = good + b"\x00" * 9                    # 以太网填充形态
    ev_pad = run_ipv4([padded])[0]
    assert ev_pad.padded and bytes(ev_pad.payload) == b"data" and not ev_pad.errors

    over = encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 17,
                        "payload": b"data", "total_len": 30})   # 声明 > 实收
    ev_over = run_ipv4([over])[0]
    assert ev_over.errors == ["truncated"]
    assert ev_over.checksum_ok is True             # 校验和按实收头验证仍成立
    assert bytes(ev_over.payload) == b"data"       # 实收字节全携带

    under = encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 17,
                         "payload": b"data", "total_len": 10})   # 声明 < 头长
    ev_under = run_ipv4([under])[0]
    assert ev_under.errors == ["length"] and bytes(ev_under.payload) == b"data"

    ev_real = run_ipv4([good[:-4]])[0]             # 真实截断：IP 头校验和只覆盖头
    assert ev_real.errors == ["truncated"]         # 头校验和仍成立、负载缺失如实报
    assert ev_real.checksum_ok is True and ev_real.payload == []


def test_ip_unsupported_version_and_config_errors():
    """矩阵 IP6：version≠4 → unsupported_version 不臆测；编码端配置错误 fail fast。"""
    blob = bytearray(encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2",
                                  "protocol": 6, "payload": b"z"}))
    blob[0] = 0x64                                  # version 6 / IHL 4
    ev = run_ipv4([bytes(blob)])[0]
    assert ev.errors == ["unsupported_version"] and ev.version == 6
    assert ev.checksum_ok is None and bytes(ev.payload) == bytes(blob)

    with pytest.raises(ValueError):
        encode_ipv4({"src": "1.2.3", "dst": "2.2.2.2", "protocol": 6, "payload": b""})
    with pytest.raises(ValueError):
        encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 6,
                     "payload": b"", "options": b"\x01\x01"})   # 非 4 倍数
    with pytest.raises(ValueError):
        encode_ipv4({"src": "1.1.1.1", "dst": "2.2.2.2", "protocol": 6,
                     "payload": b"", "frag_offset": 12})        # 非 8 倍数


# ----------------------------------------------------------------- TCP ---


def test_tc_random_matrix_roundtrip():
    """矩阵 TC1：随机矩阵 ×3 种子——边界端口（0/1/65535）× u32 seq/ack 边界 ×
    标志位集（含全 8 位）× window/urgent × 随机负载 0..1300B × 选项。"""
    for seed in (1, 2, 3):
        rng = random.Random(seed)
        specs = []
        for _ in range(30):
            opts = b"" if rng.random() < 0.7 else b"\x01" * rng.randrange(0, 4) * 4
            specs.append({
                "sport": rng.choice([0, 1, 65535, rng.getrandbits(16)]),
                "dport": rng.choice([0, 80, 65535, rng.getrandbits(16)]),
                "seq": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32)]),
                "ack": rng.choice([0, 0xFFFFFFFF, rng.getrandbits(32)]),
                "flags": rng.getrandbits(8),
                "window": rng.choice([0, 65535, rng.getrandbits(16)]),
                "urgent": rng.getrandbits(16),
                "payload": _payload(rng, rng.choice([0, 1, 19, rng.randint(0, 1300)])),
                "options": opts,
            })
        blobs = encode_tcp(specs, src="10.0.0.1", dst="10.0.0.2")
        out = run_tcp(blobs, flows=False)
        assert len(out) == len(specs) and all(isinstance(e, TcpEvent) for e in out)
        for spec, ev in zip(specs, out):
            ev.to_dict()
            assert ev.errors == [] and ev.checksum_ok is True
            assert (ev.sport, ev.dport) == (spec["sport"], spec["dport"])
            assert (ev.seq, ev.ack) == (spec["seq"], spec["ack"])
            assert ev.flags == spec["flags"] and ev.window == spec["window"]
            assert ev.urgent == spec["urgent"]
            assert ev.options_len == len(spec["options"])
            assert ev.data_offset == 5 + len(spec["options"]) // 4
            assert bytes(ev.payload) == spec["payload"]


def test_tc_flags_word_roundtrip():
    """矩阵 TC2：标志位集与可读字符串互转（编码端收字符串/位集，解码端位集）。"""
    for word in ("F", "S", "SA", "PA", "FA", "R", "FSRPAUEC", ""):
        seg = encode_tcp({"sport": 1, "dport": 2, "flags": word},
                         src="1.1.1.1", dst="2.2.2.2")
        ev = run_tcp([seg], src="1.1.1.1", dst="2.2.2.2")[0]
        assert flags_str(ev.flags) == word and not ev.errors
    with pytest.raises(ValueError):
        encode_tcp({"sport": 1, "dport": 2, "flags": "X"}, src="1.1.1.1", dst="2.2.2.2")


def test_tc_checksum_error_and_pseudo_header_sensitivity():
    """矩阵 TC3：checksum_error 注入 → tcp_checksum；伪头地址错位同样判负。"""
    seg = encode_tcp({"sport": 5, "dport": 6, "flags": "PA", "payload": b"abcdef"},
                     src="10.0.0.1", dst="10.0.0.2")
    assert run_tcp([seg])[0].checksum_ok is True

    bad = bytearray(seg)
    bad[16] ^= 0x01
    ev = run_tcp([bytes(bad)])[0]
    assert ev.errors == ["tcp_checksum"] and ev.checksum_ok is False
    assert bytes(ev.payload) == b"abcdef"          # 字段照常解出

    flipped = run_tcp([seg], src="10.0.0.99", dst="10.0.0.2")[0]
    assert flipped.errors == ["tcp_checksum"]      # 伪头参与校验的负样本


def test_tc_short_and_bad_data_offset():
    """矩阵 TC4：<20B → truncated；data_offset<5 → length；解码不中断。"""
    seg = bytearray(encode_tcp({"sport": 1, "dport": 2, "flags": "S"},
                               src="1.1.1.1", dst="2.2.2.2"))
    ev_short = run_tcp([bytes(seg[:12])])[0]
    assert ev_short.errors == ["truncated"] and ev_short.checksum_ok is None

    seg[12] = 0x30                                  # data_offset=3（<5）
    ev_off = run_tcp([bytes(seg)])[0]
    assert ev_off.errors == ["length"] and ev_off.checksum_ok is None

    ok = run_tcp([bytes(seg[:12]), bytes(seg)])[1]  # 前段缺陷不影响后段
    assert ok.flags == 0x02


def test_tc_flow_events_optional():
    """矩阵 TC5：tcp.flow 汇总（方向四元组/字节数/SYN→FIN/seq 回退），可关。"""
    hello = {"sport": 40000, "dport": 443, "seq": 1, "flags": "PA", "payload": b"hello"}
    segs = encode_tcp([
        {"sport": 40000, "dport": 443, "seq": 0, "flags": "S"},
        dict(hello),
        {"sport": 40000, "dport": 443, "seq": 7, "flags": "PA", "payload": b"pong"},
        dict(hello),                                    # seq=1 < 已见最大 7 → 重传
        {"sport": 40000, "dport": 443, "seq": 12, "flags": "F"},
        {"sport": 8443, "dport": 40000, "seq": 9, "flags": "SA"},
    ], src="10.0.0.1", dst="10.0.0.2")
    events = run_tcp(segs, flows=True)
    flows = [e for e in events if e.kind == "tcp.flow"]
    assert len(flows) == 2                          # 两个方向四元组
    fwd = flows[0]
    assert (fwd.src, fwd.sport, fwd.dst, fwd.dport) == ("10.0.0.1", 40000,
                                                        "10.0.0.2", 443)
    assert fwd.segments == 5 and fwd.bytes_total == 14   # 5+4+5（含重传段）
    assert fwd.syn and fwd.fin and fwd.retransmits == 1
    # flows=False 只出段；事件全局时间有序
    only_seg = run_tcp(segs, flows=False)
    assert all(e.kind == "tcp.segment" for e in only_seg)
    times = [(e.t_start, e.t_end) for e in events]
    assert times == sorted(times)


# ----------------------------------------------------------------- UDP ---


def test_ud_random_matrix_roundtrip():
    """矩阵 UD1：随机矩阵 ×3 种子——边界端口 × 随机负载 0..1400B（含空负载）×
    校验和恒过。"""
    for seed in (1, 2, 3):
        rng = random.Random(seed)
        specs = []
        for _ in range(30):
            specs.append({
                "sport": rng.choice([0, 1, 65535, rng.getrandbits(16)]),
                "dport": rng.choice([0, 53, 65535, rng.getrandbits(16)]),
                "payload": _payload(rng, rng.choice([0, 1, 7, rng.randint(0, 1400)])),
            })
        blobs = encode_udp(specs, src="10.0.0.1", dst="10.0.0.2")
        out = run_udp(blobs)
        assert len(out) == len(specs)
        for spec, ev in zip(specs, out):
            ev.to_dict()
            assert ev.errors == [] and ev.checksum_ok is True and not ev.padded
            assert (ev.sport, ev.dport) == (spec["sport"], spec["dport"])
            assert ev.length == 8 + len(spec["payload"])
            assert bytes(ev.payload) == spec["payload"]


def test_ud_checksum_zero_means_unverified():
    """矩阵 UD2：0x0000 = 发送方未计算 → 不校验（None、无错误）；坏值 → udp_checksum。"""
    zero = encode_udp({"sport": 1, "dport": 2, "payload": b"abc", "checksum_zero": True},
                      src="1.1.1.1", dst="2.2.2.2")
    ev = run_udp([zero])[0]
    assert ev.checksum == 0 and ev.checksum_ok is None and ev.errors == []

    bad = encode_udp({"sport": 1, "dport": 2, "payload": b"abc", "checksum_error": True},
                     src="1.1.1.1", dst="2.2.2.2")
    ev = run_udp([bad])[0]
    assert ev.errors == ["udp_checksum"] and ev.checksum_ok is False
    assert bytes(ev.payload) == b"abc"


def test_ud_length_semantics():
    """矩阵 UD3：声明 < 实收 = 填充剔除（非错误，长度值参与伪头连带校验和判负）；
    声明 > 实收 → length；<8B → truncated。"""
    short_decl = encode_udp({"sport": 1, "dport": 2, "payload": b"0123456789",
                             "length_delta": -4}, src="1.1.1.1", dst="2.2.2.2")
    ev = run_udp([short_decl], src="1.1.1.1", dst="2.2.2.2")[0]
    assert ev.errors == ["udp_checksum"]            # 长度值进伪头：连带判负
    assert ev.padded and bytes(ev.payload) == b"012345"   # 填充剔除非错误

    big_decl = encode_udp({"sport": 1, "dport": 2, "payload": b"abc",
                           "length_delta": 8}, src="1.1.1.1", dst="2.2.2.2")
    ev = run_udp([big_decl], src="1.1.1.1", dst="2.2.2.2")[0]
    assert "length" in ev.errors and not ev.padded and bytes(ev.payload) == b"abc"

    ev_t = run_udp([b"\x00\x01\x00\x02"])[0]        # 4B：头都不完整
    assert ev_t.errors == ["truncated"] and ev_t.checksum_ok is None


def test_ud_config_errors():
    """矩阵 UD4：编码端配置错误 fail fast；合成事件上游契约缺地址 → 不臆测。"""
    with pytest.raises(ValueError):
        encode_udp({"sport": 70000, "dport": 2}, src="1.1.1.1", dst="2.2.2.2")
    with pytest.raises(ValueError):
        encode_udp({"dport": 2}, src="1.1.1.1", dst="2.2.2.2")
    # 上游事件无地址（缺 src/dst 字段）：checksum_ok=None 而非误报
    events = [Ipv4Event("ipv4.packet", 0.0, 1e-4, "p", protocol=17,
                        payload=list(encode_udp({"sport": 1, "dport": 2,
                                                 "payload": b"x"},
                                                src="1.1.1.1", dst="2.2.2.2")))]
    ev = UdpDecodeNode().run({"in": events}, {})["out"][0]
    assert ev.checksum_ok is None and ev.errors == []


# ------------------------------------------------------- 跨层分路（字节层）---


def test_demux_kind_and_protocol_filtering():
    """矩阵 X1：分路语义——非本族 kind / 非本族协议号静默丢弃，字节层可见。"""
    udp_blob = encode_udp({"sport": 1, "dport": 2, "payload": b"u"},
                          src="1.1.1.1", dst="2.2.2.2")
    icmp = Ipv4Event("ipv4.packet", 3e-4, 4e-4, "i", protocol=1, src="1.1.1.1",
                     dst="2.2.2.2", payload=list(udp_blob))
    wrong_kind = Ipv4Event("ipv4.warn", 5e-4, 6e-4, "w", protocol=17,
                           src="1.1.1.1", dst="2.2.2.2", payload=list(udp_blob))
    out = UdpDecodeNode().run({"in": [icmp, wrong_kind]}, {})["out"]
    assert out == []                                 # 全部丢弃，不误报

    tcp_blob = encode_tcp({"sport": 3, "dport": 4, "flags": "S"},
                          src="1.1.1.1", dst="2.2.2.2")
    out = run_tcp([tcp_blob], flows=True, src="1.1.1.1", dst="2.2.2.2")
    assert [e.kind for e in out] == ["tcp.segment", "tcp.flow"]
    non_tcp = Ipv4Event("ipv4.packet", 1e-4, 2e-4, "u", protocol=17,
                        src="1.1.1.1", dst="2.2.2.2", payload=list(udp_blob))
    arp = EthernetEvent("ethernet.frame", 1e-4, 2e-4, "a", ethertype=0x0806)
    out4 = Ipv4DecodeNode().run({"in": [arp]}, {})["out"]
    assert out4 == []                                # 非 0x0800 帧不归 ipv4
    assert TcpDecodeNode().run({"in": [non_tcp]}, {"flows": True})["out"] == []
