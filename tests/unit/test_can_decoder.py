"""CAN 2.0A/2.0B 被动解码器回归（矩阵 CA1–CA10，docs/60-testing.md）。"""

from decodehub.decode.protocols.can.decode import CanDecodeNode, crc15
from decodehub.decode.protocols.can.encode import encode_can
from decodehub.shared.waves import DigitalWave


def _params(**overrides):
    params = {name: decl.default for name, decl in CanDecodeNode.PARAMS.items()}
    params.update(overrides)
    return params


def run_can(wave, **overrides):
    return CanDecodeNode().run({"in": wave}, _params(**overrides))["out"]


def frames(events):
    return [e for e in events if e.kind == "can.frame"]


def test_crc15_matches_polynomial_division_and_detects_flips():
    """CRC-15/CAN（poly 0x4599）位串行实现 ≡ 消息+15 零 的模 2 长除余数；
    任何单比特翻转必然改变余数（x 与 G 互素）。"""

    def _rem(bits):
        r = 0
        for b in list(bits) + [0] * 15:
            top = (r >> 14) & 1
            r = ((r << 1) & 0x7FFF) | (b & 1)
            if top:
                r ^= 0x4599
        return r

    import random

    rng = random.Random(5)
    for _ in range(20):
        msg = [rng.getrandbits(1) for _ in range(rng.randint(1, 130))]
        assert crc15(msg) == _rem(msg)
    base = [1, 0, 1, 1, 0, 0, 1]
    c0 = crc15(base)
    for i in range(len(base)):
        bad = list(base)
        bad[i] ^= 1
        assert crc15(bad) != c0


def test_ca1_std_data_frame_fields_roundtrip():
    for baud in (125e3, 500e3, 1e6):
        wave = encode_can([{"id": 0x1AB, "dlc": 2, "data": [0xDE, 0xAD]}], baud=baud)
        (f,) = frames(run_can(wave, baud=baud))
        assert (f.fmt, f.identifier, f.remote, f.dlc) == ("std", 0x1AB, False, 2)
        assert f.data_bytes == [0xDE, 0xAD]
        assert f.acked and f.crc_ok and not f.errors


def test_ca2_extended_29bit_ids():
    ids = [0x00000000, 0x1FFFFFFF, 0x18FF0102]
    wave = encode_can([{"id": i, "ext": True, "dlc": 1, "data": [0x5A]} for i in ids])
    frs = frames(run_can(wave))
    assert [(f.fmt, f.identifier) for f in frs] == [("ext", i) for i in ids]
    assert all(f.data_bytes == [0x5A] and not f.errors for f in frs)


def test_ca3_remote_frame_has_no_data_phase():
    wave = encode_can([{"id": 0x100, "remote": True, "dlc": 8}])
    (f,) = frames(run_can(wave))
    assert f.remote is True and f.dlc == 8 and f.data_bytes == []
    assert f.acked and f.crc_ok and not f.errors


def test_ca4_back_to_back_frames_with_minimum_interframe():
    pkts = [{"id": i, "dlc": 1, "data": [i & 0xFF]} for i in (0x001, 0x400, 0x7FF)]
    wave = encode_can(pkts, idle_bits=0)
    frs = frames(run_can(wave))
    assert [f.identifier for f in frs] == [0x001, 0x400, 0x7FF]
    assert all(not f.errors for f in frs)


def test_ca5_stuffing_heavy_payload_destuffed_correctly():
    wave = encode_can([{"id": 0x000, "dlc": 4, "data": [0x00, 0xFF, 0x00, 0xFF]}])
    (f,) = frames(run_can(wave))
    assert f.identifier == 0x000 and f.data_bytes == [0x00, 0xFF, 0x00, 0xFF]
    assert not f.errors  # 全帧多处 5 连同位被正确去填充


def test_ca5_stuff_error_injection_recovers():
    # 注入帧构造保证首个填充位落在数据相（ID 0x2A3 仲裁区最长 3 连同），
    # 作废时标识符已解出 → 帧事件而非告警
    pkts = [{"id": 0x2A3, "dlc": 4, "data": [0x00, 0x00, 0x00, 0x00], "stuff_error": True},
            {"id": 0x77, "dlc": 1, "data": [0x5A]}]
    frs = frames(run_can(encode_can(pkts)))
    assert frs[0].identifier == 0x2A3
    assert "stuff" in frs[0].errors
    assert frs[1].identifier == 0x77 and not frs[1].errors  # 帧作废后重同步恢复


def test_ca6_crc_error_and_no_ack():
    wave = encode_can([
        {"id": 0x123, "dlc": 1, "data": [0xAB], "crc_error": True},
        {"id": 0x456, "dlc": 1, "data": [0xCD], "acked": False},
    ])
    f1, f2 = frames(run_can(wave))
    assert f1.crc_ok is False and "crc" in f1.errors
    assert f1.data_bytes == [0xAB]  # 数值照常解出（ADR-004）
    assert f2.acked is False and "no-ack" in f2.errors
    assert f2.crc_ok and "crc" not in f2.errors


def test_ca7_can_fd_frame_warns_and_resyncs():
    pkts = [{"id": 0x123, "dlc": 2, "data": [0x01, 0x02], "fdf": True},
            {"id": 0x456, "dlc": 1, "data": [0x03]}]
    events = run_can(encode_can(pkts))
    warns = [e for e in events if e.kind == "can.warn"]
    assert any(w.errors == ["can-fd"] for w in warns)
    frs = frames(events)
    assert len(frs) == 1 and frs[0].identifier == 0x456  # FD 帧跳过后正常恢复
    assert not [e for e in events if e.errors == ["error-frame"]]


def test_ca8_truncated_capture_mid_data():
    wave = encode_can([{"id": 0x321, "dlc": 4, "data": [0x11, 0x22, 0x33, 0x44]}])
    bit_t = 1.0 / 500e3
    # 截断点 = 前导空闲 8 位 + 帧头(SOF..DLC) 19 位 + 1 个数据字节 8 位
    cut_t = wave.t_start + (8 + 19 + 8) * bit_t  # 数据相中途
    m = wave.edges_t < cut_t
    cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                      t_start=wave.t_start, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=cut_t)
    (f,) = frames(run_can(cut))
    assert f.identifier == 0x321 and "truncated" in f.errors
    assert f.crc_ok is False and f.acked is False  # 未完成校验/未读到 ACK 槽


def test_ca8_clock_drift_tolerated_by_hard_resync():
    payload = [0xA5, 0x5A, 0x00, 0xFF, 0xC3, 0x3C, 0x81, 0x7E]
    for drift in (20000, -20000):  # ±2% 发端钟差
        wave = encode_can([{"id": 0x2B2, "dlc": 8, "data": payload}], drift_ppm=drift)
        (f,) = frames(run_can(wave))
        assert f.identifier == 0x2B2 and f.data_bytes == payload
        assert not f.errors and f.crc_ok  # CRC 成立 = 每一位都采样正确


def test_ca9_inverted_probe_polarity():
    wave = encode_can([{"id": 0x5AA, "dlc": 2, "data": [0x99, 0x66]}])
    from decodehub.shared.waves import DigitalWave as DW
    lv = wave.edges_levels.copy()
    flipped = DW(channels=wave.channels, initial=wave.initial ^ 1,
                 t_start=wave.t_start, edges_t=wave.edges_t,
                 edges_levels=lv ^ 1, t_end=wave.t_end)
    base = frames(run_can(wave))[0]
    inv = frames(run_can(flipped, invert=True))[0]
    assert (inv.identifier, inv.data_bytes) == (base.identifier, base.data_bytes)
    assert not inv.errors


def test_events_globally_time_ordered_and_schema_valid():
    wave = encode_can([
        {"id": 0x1, "dlc": 1, "data": [0x0]},
        {"id": 0x2, "ext": True, "dlc": 0, "fdf": True},
        {"id": 0x3, "remote": True, "dlc": 2},
    ])
    events = run_can(wave)
    ts = [(e.t_start, e.t_end) for e in events]
    assert ts == sorted(ts)
    assert [e.to_dict()["kind"] for e in events]


def _msb(value: int, width: int) -> list[int]:
    return [(value >> k) & 1 for k in range(width - 1, -1, -1)]


def _crc_division(bits: list[int]) -> int:
    """定义级参照：消息位 + 15 个零 对 0x4599 的模 2 长除余数。"""
    r = 0
    for b in list(bits) + [0] * 15:
        top = (r >> 14) & 1
        r = ((r << 1) & 0x7FFF) | (b & 1)
        if top:
            r ^= 0x4599
    return r


def test_ca10_handcrafted_frame_anchors_layout_stuffing_crc():
    """独立于 encode_can 的锚点：手写未填充位流 + 长除 CRC + 手写 ISO 填充
    规则（含 CRC 序列末 5 连同 → 定界符前填充位），NRZ 逐位造波后解码。"""
    id11, dlc = 0x321, 1
    chosen = None
    for value in range(256):      # 找 CRC 末游程恰为 5 连同的载荷
        raw = ([0] + _msb(id11, 11) + [0, 0, 0] + _msb(dlc, 4) + _msb(value, 8))
        raw_crc = raw + _msb(_crc_division(raw), 15)
        last, run_len = raw_crc[-1], 1
        for b in reversed(raw_crc[:-1]):
            if b != last:
                break             # 只统计末位极性的真实游程
            run_len += 1
        if run_len == 5:
            chosen = value
            break
    assert chosen is not None, "未找到 CRC 末 5 连同的构造载荷"
    raw = [0] + _msb(id11, 11) + [0, 0, 0] + _msb(dlc, 4) + _msb(chosen, 8)
    raw_crc = raw + _msb(_crc_division(raw), 15)

    # 手写 ISO 填充：5 连同后插反相位；流末尾游程为 5 → 定界符前填充位
    stuffed, run_bit, run_len = [], -1, 0
    for b in raw_crc:
        if run_len == 5:
            sb = 1 - run_bit
            stuffed.append(sb)
            run_bit, run_len = sb, 1
        stuffed.append(b)
        run_bit, run_len = (run_bit, run_len + 1) if b == run_bit else (b, 1)
    if run_len == 5:
        stuffed.append(1 - run_bit)
    assert stuffed[-1] != stuffed[-2]     # 末位即定界符前填充位（反相）

    tail = [1, 0, 1] + [1] * 7            # CRC 定界 + ACK 槽(显性) + 定界 + EOF
    bt = 2e-6
    segs, cur, t = [], 1, 8 * bt          # 前导空闲
    for b in stuffed + tail:
        t += bt
        if b != cur:
            cur = b
            segs.append((t, cur))
    wave = DigitalWave.from_segments(("CAN",), 1, segs, t_end=t + bt)
    (f,) = frames(run_can(wave))
    assert f.identifier == id11 and f.fmt == "std" and f.dlc == dlc
    assert f.data_bytes == [chosen]
    assert f.acked and f.crc_ok and not f.errors

    # 编码器侧回归：同一载荷经 encode_can（含定界符前填充位的补发）亦须干净
    wave2 = encode_can([{"id": id11, "dlc": dlc, "data": [chosen]}])
    (f2,) = frames(run_can(wave2))
    assert f2.data_bytes == [chosen] and f2.acked and not f2.errors


def test_ca10_capture_starting_mid_frame_resyncs_after_idle():
    """边界：采集从帧中段开始（触发点未对准总线空闲）。首个垃圾帧按 SOF
    候选尽力解析并标注错误；空闲边界后的真实帧必须恢复解出（README 已知
    边界：帧中段起采时首个垃圾帧可能吞并紧随其后、帧间隔不足 10 隐性位的帧）。"""
    wave = encode_can([{"id": 0x111, "dlc": 1, "data": [0x00]},
                       {"id": 0x222, "dlc": 1, "data": [0x81]}], idle_bits=4)
    bit_t = 1.0 / 500e3
    start_t = (8 + 24) * bit_t            # 越过前导空闲 + 帧头，落在数据相中段
    m = wave.edges_t > start_t
    cut = DigitalWave(channels=wave.channels, initial=wave.level_at("CAN", start_t),
                      t_start=start_t, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=wave.t_end)
    events = run_can(cut)
    # 垃圾帧按 SOF 候选解析：首个事件必带告警标注（此处 r0 恰读隐性 → can-fd；
    # 垃圾位流与真 FD 帧在该位不可区分，属诚实行为）
    assert events[0].kind == "can.warn" and events[0].errors
    frs = frames(events)
    assert frs[-1].identifier == 0x222 and not frs[-1].errors   # 空闲边界后恢复
    assert [e.to_dict()["kind"] for e in events]
