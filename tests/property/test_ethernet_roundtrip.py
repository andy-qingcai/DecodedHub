"""Ethernet 10BASE-T 往返属性测试（矩阵 ET 随机轴，docs/60-testing.md）。"""

import random
import struct
import zlib

import pytest

from decodehub.decode.protocols.ethernet.decode import EthernetDecodeNode
from decodehub.decode.protocols.ethernet.encode import encode_ethernet

BCAST = 0xFFFFFFFFFFFF


def _params(**overrides):
    params = {name: decl.default for name, decl in EthernetDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_eth(wave, **overrides):
    return EthernetDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def frames(events):
    return [e for e in events if e.kind == "ethernet.frame"]


def _payload(rng: random.Random, n: int) -> bytes:
    """随机负载，掺边界字节（0x00/0xFF/0x55/0xAA 全交替/全同值形态）。"""
    pools = (
        lambda: rng.getrandbits(8),
        lambda: 0x00,
        lambda: 0xFF,
        lambda: 0x55,
        lambda: 0xAA,
    )
    return bytes(pools[rng.randrange(len(pools))]() for _ in range(n))


def _random_frames(rng: random.Random, n: int) -> list[tuple]:
    out = []
    for _ in range(n):
        mac = rng.choice([BCAST, 0x0180C2000001, 0x001122334455,
                          rng.getrandbits(48) | (1 << 40),   # 组播（首字节 LSB=1）
                          rng.getrandbits(47)])              # 单播
        kind = rng.random()
        if kind < 0.55:                                      # EtherType II
            t_or_l = rng.choice([0x0800, 0x0806, 0x86DD, rng.randint(0x0600, 0xFFFF)])
            plen = rng.choice([46, 47, rng.randint(46, 120), rng.randint(46, 1500)])
            data = _payload(rng, plen)
        elif kind < 0.8:                                     # 长度域 + LLC
            t_or_l = rng.choice([0, 1, 45, 46, rng.randint(1, 1500)])
            data = _payload(rng, t_or_l)
        else:                                                # 单 VLAN tag
            inner = rng.choice([0x0800, 0x0806])
            tci = rng.getrandbits(16) & ~0x1000              # DEI=0 位保留形态
            plen = rng.randint(46, 300)
            data = struct.pack(">H", tci) + struct.pack(">H", inner) + _payload(rng, plen)
            t_or_l = 0x8100
        out.append((mac, rng.getrandbits(48), t_or_l, data))
    return out


def _expect(f, p):
    """按编码语义推断解码端期望（padding/tag 由帧结构决定）。"""
    dst, src, t_or_l, data = p
    assert f.dst_mac == dst and f.src_mac == src and f.t_or_l == t_or_l
    assert f.fcs_ok and not f.errors
    if t_or_l == 0x8100:                                     # tag 被解析进头部
        tci, inner = struct.unpack(">HH", data[:4])
        assert f.vlan and f.vid == (tci & 0x0FFF)
        assert not f.llc and f.ethertype == inner
        body = data[4:]
        assert f.payload == list(body + b"\x00" * max(0, 42 - len(body)))
        assert not f.padded          # EtherType 帧填充 L2 不可判定，原样携带
    elif t_or_l >= 0x0600:
        assert not f.vlan and not f.llc and f.ethertype == t_or_l
        assert f.payload == list(data + b"\x00" * max(0, 46 - len(data)))
        assert not f.padded          # 同上
    else:                                                    # LLC：填充被剔除
        assert f.llc and f.length == t_or_l and f.ethertype == 0
        assert f.payload == list(data)
        assert f.padded == (len(data) < 46)                  # 声明==实际且 <46：发送方未按规范填充


def test_et_random_matrix_roundtrip():
    """decode(encode(x)) == x：Eth-II/LLC/单 VLAN tag × 随机负载 0..1500 ×
    广播/组播/单播 MAC × ifg {0(→2), 96, 400} 位 × 发端钟差 ±2%（docs/60 矩阵 ET1）。"""
    for seed, drift, ifg in ((1, 0, 96), (2, 20000, 0), (3, -15000, 400)):
        rng = random.Random(seed)
        pkts = _random_frames(rng, 8)
        wave = encode_ethernet(pkts, ifg_bits=ifg, drift_ppm=drift)
        evs = run_eth(wave)
        frs = frames(evs)
        assert len(frs) == len(pkts)
        for f, p in zip(frs, pkts):
            _expect(f, p)
        assert all(e.kind == "ethernet.frame" for e in evs)  # 无告警事件


def test_et_extreme_payload_shapes():
    """边界负载形态：全 0xFF（全同值位）/ 全 0x55（帧内近乎全交替，T2 间隔
    仅 SFD 一处）/ 1500 字节最大帧（1518B 恰不 giant）（docs/60 矩阵 ET2）。"""
    cases = [
        (BCAST, 0x001122334455, 0x0800, b"\xFF" * 1500),
        (0x0180C2000001, 0x001122334455, 0x0800, b"\x55" * 1500),
        (0x001122334455, BCAST, 0x0800, b"\xAA" * 46),
    ]
    evs = run_eth(encode_ethernet(cases, jitter_ui=0.08, drift_ppm=8000, seed=11))
    frs = frames(evs)
    assert len(frs) == 3
    for f, (_d, _s, t, data) in zip(frs, cases):
        assert not f.errors and f.fcs_ok and f.ethertype == t
        assert f.payload == list(data) and f.frame_len == len(data) + 18
        assert not f.padded
    assert frs[0].frame_len == 1518                          # 最大合法帧


def test_et_vlan_tag_resolution():
    """0x8100 单 tag：TCI→vid（12 位）、内层 EtherType 后移、payload 从 tag 后起
    （docs/60 矩阵 ET3）。"""
    tci = (0b101 << 13) | (0b1 << 12) | 0x2EE                # PCP=5 / DEI=1 / vid=750
    data = struct.pack(">H", tci) + b"\x08\x00" + bytes(range(46, 46 + 50))
    evs = run_eth(encode_ethernet(
        [(BCAST, 0x001122334455, 0x8100, data)], drift_ppm=10000))
    f = frames(evs)[0]
    assert f.vlan and f.vid == 0x2EE and f.ethertype == 0x0800 and not f.errors
    assert f.payload == list(bytes(range(46, 46 + 50)))


def test_et_llc_and_padding_semantics():
    """长度域帧：填充按 length 剔除并标记 padded；EtherType 帧负载（含发送方
    补零）原样携带——填充在 L2 不可判定，裁剪归上层长度字段（docs/60 矩阵 ET4）。"""
    pkts = [
        (BCAST, 0x001122334455, 4, b"\x01\x02\x03\x04"),      # LLC 4B → 填充剔除
        (BCAST, 0x001122334455, 0x0800, b"\x45\x00\x08\x00"),  # Eth-II 4B → 填充不可判定
        (BCAST, 0x001122334455, 46, bytes(range(46))),        # LLC 恰 46B → 无填充
    ]
    evs = run_eth(encode_ethernet(pkts))
    f_llc, f_eth, f_full = frames(evs)
    assert f_llc.llc and f_llc.length == 4 and f_llc.payload == [1, 2, 3, 4]
    assert f_llc.padded and f_llc.frame_len == 64 and not f_llc.errors
    assert not f_eth.llc and f_eth.ethertype == 0x0800
    assert len(f_eth.payload) == 46 and f_eth.payload[:4] == [0x45, 0x00, 8, 0]
    assert not f_eth.padded                                   # L2 无法区分数据与填充
    assert f_full.llc and f_full.length == 46 and not f_full.padded


def test_et_fcs_error_injection_recovers():
    """fcs_error_at 首/中/尾逐帧注入：fcs 错误字段 + fcs_ok=False、字段照常解出、
    后续帧零误差（docs/60 矩阵 ET5）。"""
    rng = random.Random(5)
    pkts = [(0x001122334455, BCAST, 0x0800, _payload(rng, rng.randint(46, 200)))
            for _ in range(5)]
    for at in (0, 2, 4):
        evs = run_eth(encode_ethernet(pkts, fcs_error_at=at))
        frs = frames(evs)
        assert [f.fcs_ok for f in frs] == [at != i for i in range(5)]
        assert "fcs" in frs[at].errors and frs[at].ann_class == "err"
        for i, f in enumerate(frs):
            if i != at:
                assert not f.errors and f.payload == list(pkts[i][3])


def test_et_runt_injection_recovers():
    """runt_at 注入：帧截断为 32B → runt 错误、fcs_ok=None（结构不可信），
    前后帧不受影响（docs/60 矩阵 ET6）。"""
    rng = random.Random(6)
    pkts = [(0x001122334455, BCAST, 0x0800, _payload(rng, rng.randint(46, 100)))
            for _ in range(4)]
    evs = run_eth(encode_ethernet(pkts, runt_at=1))
    frs = frames(evs)
    assert len(frs) == 4
    assert "runt" in frs[1].errors and frs[1].fcs_ok is None and frs[1].frame_len == 36
    assert not frs[0].errors and not frs[2].errors and not frs[3].errors


def test_et_alignment_error_injection():
    """extra_bits_at 尾部多 1 位：alignment 错误、帧字节完整（FCS 仍校验成立）、
    解码不中断（docs/60 矩阵 ET7）。"""
    rng = random.Random(7)
    pkts = [(0x001122334455, BCAST, 0x0800, _payload(rng, rng.randint(46, 100)))
            for _ in range(3)]
    evs = run_eth(encode_ethernet(pkts, extra_bits_at=1))
    frs = frames(evs)
    assert len(frs) == 3
    assert "alignment" in frs[1].errors and frs[1].fcs_ok
    assert not frs[0].errors and not frs[2].errors


def test_et_ifg_and_preamble_perturbation():
    """IFG 扰动（0→2 位下限 / 96 标准 / 400 大间隔）与前导码缺损
    （56→16→8→0 位，SFD 恒在）同步恢复，全部零误差（docs/60 矩阵 ET8）。"""
    rng = random.Random(8)
    pkts = [(0x001122334455, BCAST, 0x0800, _payload(rng, rng.randint(46, 150)))
            for _ in range(4)]
    for ifg in (0, 1, 96, 400):
        evs = run_eth(encode_ethernet(pkts, ifg_bits=ifg))
        assert len(frames(evs)) == 4 and all(not f.errors for f in frames(evs)), ifg
    for pre in (56, 16, 8, 0):
        evs = run_eth(encode_ethernet(pkts, preamble_bits=pre, jitter_ui=0.05, seed=2))
        frs = frames(evs)
        assert len(frs) == 4 and all(not f.errors for f in frs), pre
        assert all(f.payload == list(p[3]) for f, p in zip(frs, pkts))


def test_et_jitter_drift_tolerance():
    """抖动 0.05–0.15 UI × 钟差 ±2% 交错 × 多种子：锚定采样逐位重锚吸收
    （docs/60 矩阵 ET9）。"""
    rng = random.Random(9)
    pkts = [(rng.getrandbits(48), BCAST, 0x0800, _payload(rng, rng.randint(46, 400)))
            for _ in range(4)]
    for seed, jit, drift in ((1, 0.05, 0), (2, 0.1, 20000), (3, 0.15, -20000),
                             (4, 0.1, 8000), (5, 0.05, -15000)):
        evs = run_eth(encode_ethernet(pkts, jitter_ui=jit, drift_ppm=drift,
                                      ifg_bits=seed, seed=seed))
        frs = frames(evs)
        assert len(frs) == 4
        for f, p in zip(frs, pkts):
            _expect(f, p)


def test_et_config_errors_fail_fast():
    """配置错误 fail fast：speed 非 10m / 通道缺失 / TD+==TD− / 长度域与 payload
    不一致 / preamble 非字节对齐（docs/60 矩阵 ET10）。"""
    wave = encode_ethernet([(BCAST, 0x001122334455, 0x0800, bytes(46))])
    with pytest.raises(ValueError, match="10m"):
        encode_ethernet([], speed="100m")
    with pytest.raises(ValueError, match="preamble_bits"):
        encode_ethernet([], preamble_bits=10)
    with pytest.raises(ValueError, match="不一致"):
        encode_ethernet([(BCAST, 0x001122334455, 20, bytes(10))])
    with pytest.raises(ValueError, match="TD−"):
        run_eth(wave, tdp="TD+", tdm="TD+")
    with pytest.raises(ValueError, match="不存在"):
        run_eth(wave, tdp="TD+", tdm="NOPE")


def test_et_polarity_inversion_is_self_consistent():
    """极性惯例自洽（docs/60 矩阵 ET11）：编码器/解码器同取反（全部落值取反
    的等价波形）解码一致——TD+/TD− 探头对调后 bit 流取反，仅帧内容失效而非
    解码崩溃。"""
    wave = encode_ethernet([(BCAST, 0x001122334455, 0x0800, bytes(range(46, 92)))])
    evs = run_eth(wave)
    assert not frames(evs)[0].errors
    # 探头对调 = 差分取反：Manchester 位值全部翻转 → 解码端诚实报 SFD/FCS 失配
    swapped = run_eth(wave, tdp="TD-", tdm="TD+")
    frs = frames(swapped)
    assert frs and frs[0].errors and not frs[0].fcs_ok    # 诚实失败，不误报成功
