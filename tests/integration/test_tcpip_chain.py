"""TCP/IP 分层链全链路测试（图路径，非节点直调）。

链：``ethernet → ipv4 → {tcp, udp}``（ADR-027 链式锁定）。测试代码用
``protocols.ethernet.encode`` 公开 API 组帧承载 IPv4/TCP/UDP，经会话编排
（lock ethernet → lock ipv4 → lock tcp/udp → run_decode）解码，逐层断言
头部字段与最终 payload 字节无损；错误注入覆盖 IP 头校验和 / TCP 校验和 /
UDP 长度 / 分片（MF=1）/ 未知协议号（ICMP=1 分路丢弃）。
"""

from __future__ import annotations

import pytest

from decodehub.app import services
from decodehub.app.session import SessionState
from decodehub.decode.bindings import graph_fingerprint
from decodehub.decode.synth import save_kingst_csv
from decodehub.decode.protocols.ethernet.encode import encode_ethernet
from decodehub.decode.protocols.ipv4.encode import encode_ipv4
from decodehub.decode.protocols.tcp.encode import encode_tcp
from decodehub.decode.protocols.udp.encode import encode_udp

CLIENT = "10.0.0.1"
SERVER = "10.0.0.2"
UDP_CLIENT = "10.0.0.3"
UDP_SERVER = "10.0.0.4"
# 以太网层 MAC（与 IP 层地址无关；encode_ethernet 收 48 位 int 或 6 字节）
MAC_SRV = bytes.fromhex("aabbcc000002")
MAC_CLI = bytes.fromhex("aabbcc000001")
MAC_UCLI = bytes.fromhex("aabbcc000003")
MAC_USRV = bytes.fromhex("aabbcc000004")
TCP_PAYLOAD = b"ping-tcp-payload"          # 16B
UDP_PAYLOAD = b"udp-payload-bytes"         # 17B


def _capture_frames() -> list[tuple]:
    """12 个以太网帧：TCP 一条双向流 + UDP + 五种错误/分路注入样本。"""
    to_server = dict(src=CLIENT, dst=SERVER)
    to_client = dict(src=SERVER, dst=CLIENT)
    tcp_s2c = encode_tcp(
        [{"sport": 443, "dport": 40000, "seq": 9000, "ack": 1001, "flags": "SA"}],
        src=SERVER, dst=CLIENT)[0]
    # 分片首片：20B 纯 TCP 头（ACK），无 payload——MF=1 如实报告不重组
    frag_seg = encode_tcp([{"sport": 40003, "dport": 80, "seq": 9, "flags": "A"}],
                          src=CLIENT, dst=SERVER)[0]
    tcp_bad_csum = bytearray(encode_tcp(
        [{"sport": 40002, "dport": 80, "seq": 8, "flags": "PA", "payload": b"x"}],
        src=CLIENT, dst=SERVER)[0])
    tcp_bad_csum[16] ^= 0xFF                  # 坏 TCP 校验和
    return [
        # -- TCP 双向流（客户端 40000 → 服务端 443）--
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "payload":
            encode_tcp({"sport": 40000, "dport": 443, "seq": 1000, "flags": "S"},
                       src=CLIENT, dst=SERVER)})),
        (MAC_CLI, MAC_SRV, 0x0800, encode_ipv4({**to_client, "protocol": 6, "payload": tcp_s2c})),
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "payload":
            encode_tcp({"sport": 40000, "dport": 443, "seq": 1001, "ack": 9001,
                        "flags": "PA", "payload": TCP_PAYLOAD}, src=CLIENT, dst=SERVER)})),
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "payload":
            encode_tcp({"sport": 40000, "dport": 443, "seq": 1017, "ack": 9001,
                        "flags": "PA", "payload": b"pong"}, src=CLIENT, dst=SERVER)})),
        # seq=1001 重复（< 流内已见最大 seq 1017）→ 流汇总 retransmits=1
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "payload":
            encode_tcp({"sport": 40000, "dport": 443, "seq": 1001, "ack": 9001,
                        "flags": "PA", "payload": TCP_PAYLOAD}, src=CLIENT, dst=SERVER)})),
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "payload":
            encode_tcp({"sport": 40000, "dport": 443, "seq": 1021, "ack": 9001,
                        "flags": "FA"}, src=CLIENT, dst=SERVER)})),
        # -- UDP --
        (MAC_USRV, MAC_UCLI, 0x0800, encode_ipv4({**to_server, "src": UDP_CLIENT,
            "dst": UDP_SERVER, "protocol": 17, "payload":
            encode_udp({"sport": 5353, "dport": 53, "payload": UDP_PAYLOAD},
                       src=UDP_CLIENT, dst=UDP_SERVER)})),
        # -- 未知协议号（ICMP=1）：tcp/udp 分路均不消费，仅 ipv4 层可见 --
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({"src": CLIENT, "dst": SERVER,
                                              "protocol": 1, "payload": b"\x08\x00\xf7\xffping"})),
        # -- 注入：IP 头校验和错（内含干净 TCP 段）--
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6,
            "checksum_error": True, "payload":
            encode_tcp({"sport": 40001, "dport": 80, "seq": 7, "flags": "A"},
                       src=CLIENT, dst=SERVER)})),
        # -- 注入：TCP 校验和错 --
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6,
            "payload": bytes(tcp_bad_csum)})),
        # -- 注入：UDP 长度错 --
        (MAC_USRV, MAC_UCLI, 0x0800, encode_ipv4({"src": UDP_CLIENT, "dst": UDP_SERVER,
            "protocol": 17, "payload":
            encode_udp({"sport": 5000, "dport": 5001, "payload": b"short-len",
                        "length_delta": 8}, src=UDP_CLIENT, dst=UDP_SERVER)})),
        # -- 注入：IPv4 分片首片（MF=1）--
        (MAC_SRV, MAC_CLI, 0x0800, encode_ipv4({**to_server, "protocol": 6, "mf": True,
                                              "payload": frag_seg})),
    ]


@pytest.fixture()
def chain(tmp_path):
    """单源会话：12 帧采集 + 图路径四把链式锁（ethernet→ipv4→tcp/udp）。"""
    p = tmp_path / "cap1.csv"
    save_kingst_csv(encode_ethernet(_capture_frames()), p)
    st = SessionState()
    services.ingest(st, str(p), None, None)
    services.lock_protocol(st, "ethernet", {}, None)
    services.lock_protocol(st, "ipv4", {}, None)
    services.lock_protocol(st, "tcp", {}, None)
    services.lock_protocol(st, "udp", {}, None)
    services.run_decode(st, None, None)
    return st


def _events(st, lock: str, kind: str):
    return [e for e in st.reports[f"cap1|{lock}"].events if e.kind == kind]


class TestChainLockShape:
    def test_four_locks_chained(self, chain):
        assert set(chain.reports) == {"cap1|ethernet", "cap1|ipv4",
                                      "cap1|tcp", "cap1|udp"}
        lk_ip = chain.locks["cap1|ipv4"]
        lk_tcp = chain.locks["cap1|tcp"]
        lk_udp = chain.locks["cap1|udp"]
        assert lk_ip.graph_kind == lk_tcp.graph_kind == lk_udp.graph_kind == "chained"
        assert lk_ip.upstream_key == "cap1|ethernet"
        assert lk_tcp.upstream_key == "cap1|ipv4"
        assert lk_udp.upstream_key == "cap1|ipv4"
        # 上游图指纹一致；克隆保真——下游图内嵌上游整图
        assert lk_ip.upstream_fp == graph_fingerprint(chain.locks["cap1|ethernet"].graph)
        assert lk_tcp.upstream_fp == graph_fingerprint(lk_ip.graph)
        assert "up_ethernet_decode" in lk_ip.graph.nodes
        # 多级链嵌套前缀（ADR-027 后果段）：up_up_ = 内嵌 ipv4 锁再内嵌 ethernet 锁
        assert {"up_up_pick", "up_up_ethernet_decode", "up_ipv4_decode",
                "tcp_decode"} == set(lk_tcp.graph.nodes)

    def test_all_events_pass_schema(self, chain):
        for report in chain.reports.values():
            for ev in report.events:
                ev.to_dict()          # schema 校验（kind/字段/错误码）不过即抛


class TestLayeredDecode:
    def test_ethernet_layer(self, chain):
        frames = _events(chain, "ethernet", "ethernet.frame")
        assert len(frames) == 12
        assert all(f.ethertype == 0x0800 and f.fcs_ok for f in frames)

    def test_ipv4_layer_fields(self, chain):
        pkts = _events(chain, "ipv4", "ipv4.packet")
        assert len(pkts) == 12
        syn = pkts[0]
        assert syn.src == CLIENT and syn.dst == SERVER
        assert syn.version == 4 and syn.ihl == 5 and syn.protocol == 6
        assert syn.ttl == 64 and syn.total_len == 40
        assert syn.payload == list(encode_tcp(
            {"sport": 40000, "dport": 443, "seq": 1000, "flags": "S"},
            src=CLIENT, dst=SERVER))
        assert syn.padded                      # 最小帧填充被 total_len 裁剪
        assert not syn.errors and syn.checksum_ok

    def test_ipv4_demux_counts(self, chain):
        pkts = _events(chain, "ipv4", "ipv4.packet")
        protos = [p.protocol for p in pkts]
        assert protos.count(6) == 9 and protos.count(17) == 2 and protos.count(1) == 1
        # ICMP 包在 ipv4 层完整可见（分路不吞上游报告）
        icmp = next(p for p in pkts if p.protocol == 1)
        assert icmp.payload == list(b"\x08\x00\xf7\xffping") and not icmp.errors

    def test_ipv4_checksum_error_injection(self, chain):
        bad = _events(chain, "ipv4", "ipv4.packet")[8]
        assert bad.errors == ["ip_checksum"] and bad.checksum_ok is False
        assert bad.src == CLIENT and bad.dst == SERVER      # 字段照常解出

    def test_ipv4_fragment_reported_not_reassembled(self, chain):
        frag = _events(chain, "ipv4", "ipv4.packet")[11]
        assert frag.mf is True and frag.frag_offset == 0 and frag.df is False
        assert frag.total_len == 40 and frag.payload       # 负载原样携带（20B TCP 头）
        assert not frag.errors

    def test_tcp_layer_segments(self, chain):
        segs = _events(chain, "tcp", "tcp.segment")
        assert len(segs) == 9                              # 12 包 - 2 UDP - 1 ICMP
        syn, synack, push, pong, dup, fin = segs[:6]
        assert (syn.sport, syn.dport) == (40000, 443)
        assert syn.flags == 0x02 and syn.seq == 1000       # SYN
        assert synack.flags == 0x12 and synack.ack == 1001  # SYN|ACK，方向相反
        assert (push.sport, push.dport) == (40000, 443)
        assert push.flags == 0x18 and push.seq == 1001     # PSH|ACK
        assert bytes(push.payload) == TCP_PAYLOAD          # payload 逐字节无损
        assert push.checksum_ok and not push.errors
        assert bytes(dup.payload) == TCP_PAYLOAD and dup.seq == 1001
        assert fin.flags == 0x11 and not fin.payload       # FIN|ACK
        # 错误注入段
        assert segs[7].errors == ["tcp_checksum"] and segs[7].checksum_ok is False
        assert segs[7].sport == 40002
        # 分片首片的 TCP 头照常解出（payload 空）；IP 层错误不向下污染
        frag_seg = segs[8]
        assert frag_seg.sport == 40003 and frag_seg.flags == 0x10
        assert frag_seg.payload == [] and frag_seg.checksum_ok

    def test_tcp_flow_aggregation(self, chain):
        flows = _events(chain, "tcp", "tcp.flow")
        assert len(flows) == 5                             # 5 个方向四元组
        client_flow = next(f for f in flows if f.sport == 40000)
        server_flow = next(f for f in flows if f.dport == 40000)
        assert client_flow.src == CLIENT and client_flow.dst == SERVER
        assert client_flow.segments == 5 and client_flow.bytes_total == 36  # 16+4+16
        assert client_flow.syn and client_flow.fin and not client_flow.rst
        assert client_flow.retransmits == 1                # seq 回退（1001 < 1017）
        assert server_flow.segments == 1 and server_flow.syn and not server_flow.fin

    def test_udp_layer(self, chain):
        dgs = _events(chain, "udp", "udp.datagram")
        assert len(dgs) == 2
        q = dgs[0]
        assert (q.sport, q.dport) == (5353, 53)
        assert bytes(q.payload) == UDP_PAYLOAD             # payload 逐字节无损
        assert q.checksum_ok and q.length == 8 + len(UDP_PAYLOAD) and not q.errors
        # 长度错注：声明 ≠ 8+实收 → length；长度值参与伪头 → 连带校验和判负
        bad = dgs[1]
        assert "length" in bad.errors and bad.checksum_ok is False

    def test_demux_isolation_unknown_protocol(self, chain):
        """ICMP=1 被 tcp/udp 分路丢弃且计数可见：只出现在 ipv4 层。"""
        tcp_segs = _events(chain, "tcp", "tcp.segment")
        udp_dgs = _events(chain, "udp", "udp.datagram")
        assert all(s.sport != 0 for s in tcp_segs)
        assert len(tcp_segs) == 9 and len(udp_dgs) == 2    # 计数不受 ICMP 影响
        tcp_counts = chain.reports["cap1|tcp"].counts()
        assert tcp_counts["by_kind"] == {"tcp.segment": 9, "tcp.flow": 5}
        assert chain.reports["cap1|udp"].counts()["total"] == 2

    def test_export_and_timing_on_chained_reports(self, chain, tmp_path,
                                                  monkeypatch):
        monkeypatch.setenv("MPLBACKEND", "Agg")
        p_csv = services.export_events(chain, "csv", str(tmp_path / "t.csv"),
                                       None, protocol="tcp")
        assert "tcp.segment" in p_csv.read_text(encoding="utf-8")
        png, table = services.render_timing(chain, None, None, 60, 150,
                                            None, protocol="ipv4")
        from pathlib import Path

        assert Path(png).is_file() and table.strip()
