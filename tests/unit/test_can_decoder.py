"""CAN 2.0A/2.0B + CAN FD 被动解码器回归（矩阵 CA1–CA10 / CF1–CF10，docs/60-testing.md）。"""

from decodehub.decode.protocols.can.decode import CanDecodeNode, crc15, crc17, crc21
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
    任何单比特翻转必然改变余数（x 与 G 互素）。FD 的 CRC-17/21 另以 ISO
    目录黄金向量锚定（catalog check 值，独立于实现与编码器）。"""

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
    assert crc17([int(c) for c in "".join(f"{ord(c):08b}" for c in "123456789")]) == 0x04F03
    assert crc21([int(c) for c in "".join(f"{ord(c):08b}" for c in "123456789")]) == 0x0ED841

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


def test_ca7_can_fd_frames_decode_and_stream_continues():
    """FD 帧（FDF 隐性）真实解析，不再告警跳过；后续经典帧零误差恢复。"""
    pkts = [{"id": 0x123, "dlc": 2, "data": [0x01, 0x02], "fdf": True},
            {"id": 0x456, "dlc": 1, "data": [0x03]}]
    frs = frames(run_can(encode_can(pkts)))
    assert len(frs) == 2
    assert (frs[0].fd, frs[0].brs, frs[0].identifier, frs[0].dlc) == (True, False, 0x123, 2)
    assert frs[0].data_bytes == [0x01, 0x02] and not frs[0].errors
    assert (frs[1].fd, frs[1].identifier) == (False, 0x456) and not frs[1].errors
    assert all(e.kind == "can.frame" for e in run_can(encode_can(pkts)))  # 无告警事件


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
    候选尽力解析并标注错误（FDF 位恰为 1 时按真实 FD 帧解析，垃圾位流与
    真 FD 帧在该位不可区分，属诚实行为）；空闲边界后的真实帧必须恢复解出
    （README 已知边界：帧间隔不足 10 隐性位时紧随帧可能被作废帧吞并）。"""
    wave = encode_can([{"id": 0x111, "dlc": 1, "data": [0x00]},
                       {"id": 0x222, "dlc": 1, "data": [0x81]}], idle_bits=8)
    bit_t = 1.0 / 500e3
    start_t = (8 + 24) * bit_t            # 越过前导空闲 + 帧头，落在数据相中段
    m = wave.edges_t > start_t
    cut = DigitalWave(channels=wave.channels, initial=wave.level_at("CAN", start_t),
                      t_start=start_t, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=wave.t_end)
    events = run_can(cut)
    assert events[0].errors               # 垃圾帧诚实标注，不静默
    frs = frames(events)
    assert frs[-1].identifier == 0x222 and not frs[-1].errors   # 空闲边界后恢复
    assert [e.to_dict()["kind"] for e in events]


# ---- CAN FD（矩阵 CF，docs/60-testing.md）--------------------------------

def _fd_len(dlc: int) -> int:
    """FD DLC → 载荷字节数（ISO 11898-1：9→12 … 15→64）。"""
    return {9: 12, 10: 16, 11: 20, 12: 24, 13: 32, 14: 48, 15: 64}.get(dlc, dlc)


def test_cf1_fd_std_frame_arbitration_rate_only():
    """CF1：FD 标准帧 BRS=0（全帧仲裁速率）字段往返。"""
    wave = encode_can([{"id": 0x1AB, "fdf": True, "brs": False,
                        "dlc": 3, "data": [0xDE, 0xAD, 0x00]}])
    (f,) = frames(run_can(wave))
    assert (f.fd, f.brs, f.esi, f.fmt) == (True, False, False, "std")
    assert (f.identifier, f.dlc, f.data_bytes) == (0x1AB, 3, [0xDE, 0xAD, 0x00])
    assert f.acked and f.crc_ok and not f.errors


def test_cf2_fd_ext_frame_brs_dual_rate():
    """CF2：FD 扩展帧 + BRS=1 双速率（仲裁 500k / 数据 2M）。"""
    data = [0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xAA, 0xBB, 0xCC]
    wave = encode_can([{"id": 0x18FF0102, "ext": True, "fdf": True, "brs": True,
                        "dlc": 9, "data": data}],
                      baud=500e3, data_baud=2e6)
    (f,) = frames(run_can(wave, baud=500e3, data_baud=2e6))
    assert (f.fd, f.brs, f.esi, f.fmt) == (True, True, False, "ext")
    assert (f.identifier, f.dlc) == (0x18FF0102, 9)
    assert f.data_bytes == data and f.acked and f.crc_ok and not f.errors


def test_cf3_fd_dlc_mapping_and_crc17_crc21_boundary():
    """CF3：DLC 9–15 → 12/16/20/24/32/48/64 字节；≤16 字节走 CRC-17，
    ≥20 字节走 CRC-21（11→20 为 CRC21 下边界）。"""
    for dlc in (9, 10, 11, 12, 13, 14, 15):
        data = [(0x30 + k) & 0xFF for k in range(_fd_len(dlc))]
        wave = encode_can([{"id": 0x2B2, "fdf": True, "brs": True,
                            "dlc": dlc, "data": data}],
                          baud=500e3, data_baud=2e6)
        (f,) = frames(run_can(wave, baud=500e3, data_baud=2e6))
        assert f.dlc == dlc and f.data_bytes == data
        assert f.crc_ok and not f.errors   # CRC 选择随载荷自动切换


def test_cf4_fd_stuff_heavy_payload_sbc_accounting():
    """CF4：填充密集 FD 帧（SOF..数据域多处 5 连同）→ SBC 计数校验成立。"""
    data = [0x00, 0x00, 0xFF, 0xFF, 0x00, 0x00, 0xFF, 0x00, 0x00, 0x00, 0x00, 0x00]
    wave = encode_can([{"id": 0x000, "fdf": True, "brs": True,
                        "dlc": 9, "data": data}], baud=500e3, data_baud=2e6)
    (f,) = frames(run_can(wave, baud=500e3, data_baud=2e6))
    assert f.identifier == 0x000 and f.data_bytes == data
    assert f.crc_ok and not f.errors   # SBC 与动态填充数一致（错则 sbc 错误）


def test_cf5_fd_sbc_error_flagged_crc_unaffected():
    """CF5：SBC 域翻转（sbc_error）→ sbc 错误字段；CRC 域不含 SBC → crc_ok。"""
    data = [0x00] * 6 + [0xFF] * 3 + [0x00] * 3   # 保证 ≥1 动态填充位
    wave = encode_can([{"id": 0x123, "fdf": True, "brs": True, "dlc": 9,
                        "data": data, "sbc_error": True}], baud=500e3, data_baud=2e6)
    (f,) = frames(run_can(wave, baud=500e3, data_baud=2e6))
    assert "sbc" in f.errors
    assert f.crc_ok and f.data_bytes == data


def test_cf6_fd_crc_error_and_no_ack():
    """CF6：FD 帧 crc_error / acked=False 注入 → 错误字段、数值照常解出。"""
    wave = encode_can([
        {"id": 0x123, "fdf": True, "dlc": 1, "data": [0xAB], "crc_error": True},
        {"id": 0x456, "fdf": True, "brs": True, "dlc": 1, "data": [0xCD],
         "acked": False},
    ], baud=500e3, data_baud=2e6)
    f1, f2 = frames(run_can(wave, baud=500e3, data_baud=2e6))
    assert f1.crc_ok is False and "crc" in f1.errors and f1.data_bytes == [0xAB]
    assert f2.acked is False and "no-ack" in f2.errors and f2.crc_ok


def test_cf7_fd_dual_rate_transparent_over_drift():
    """CF7：BRS 双速率 × 发端钟差 ±2%——硬同步 + SSP 切换对速率差透明。"""
    data = list(range(12))
    for drift in (20000, -20000):
        wave = encode_can([{"id": 0x3A3, "fdf": True, "brs": True, "esi": False,
                            "dlc": 9, "data": data}],
                          baud=500e3, data_baud=2e6, drift_ppm=drift)
        (f,) = frames(run_can(wave, baud=500e3, data_baud=2e6))
        assert f.data_bytes == data and not f.errors and f.crc_ok


def test_cf8_fd_truncated_capture_mid_crc():
    """CF8：FD 帧在 CRC 域中途截断 → truncated + crc_ok=False（ID 已解出）。"""
    wave = encode_can([{"id": 0x321, "fdf": True, "brs": True, "dlc": 9,
                        "data": list(range(12))}], baud=500e3, data_baud=2e6)
    bt_a = 1.0 / 500e3
    # 截断点：前导空闲 8 位仲裁位 + 帧头 22 位 + 12 字节数据相（数据速率）
    cut_t = wave.t_start + (8 + 22) * bt_a + 12 * 8 * (1.0 / 2e6) + 8 * bt_a
    m = wave.edges_t < cut_t
    cut = DigitalWave(channels=wave.channels, initial=wave.initial,
                      t_start=wave.t_start, edges_t=wave.edges_t[m],
                      edges_levels=wave.edges_levels[m], t_end=cut_t)
    (f,) = frames(run_can(cut, baud=500e3, data_baud=2e6))
    assert f.identifier == 0x321 and f.fd and "truncated" in f.errors
    assert f.crc_ok is False


def _crc17_division(bits: list[int]) -> int:
    """定义级参照：消息位 + 17 个零 对 0x1685B 的模 2 长除余数。"""
    r = 0
    for b in list(bits) + [0] * 17:
        top = (r >> 16) & 1
        r = ((r << 1) & 0x1FFFF) | (b & 1)
        if top:
            r ^= 0x1685B
    return r


def test_cf9_handcrafted_fd_frame_anchors_fd_layout():
    """独立锚点（不依赖 encode_can 自证）：手写 FD 位流——头手工 5 连同填充、
    SBC 格雷码 + 偶校验、长除 CRC-17（覆盖含填充位的线码流）、固定填充
    （SBC+CRC 域每 4 位后 + 末位后各一颗、取反前位）、CRC 定界符后切回仲裁
    速率，NRZ 双速率逐位造波后解码。双载荷：其一数据末 5 连同（尾随填充位
    手工计入 CRC 覆盖域与 SBC 计数），其一正常收尾。"""
    id11, dlc = 0x1AB, 9
    for data in ([0x00, 0x00, 0xFF, 0xFF, 0x00, 0xFF, 0x00, 0x00, 0x00, 0xFF, 0x00, 0x55],
                 [0x00, 0x00, 0xFF, 0xFF, 0x00, 0xFF, 0x00, 0x00, 0x00, 0xFF, 0x00, 0x00]):
        # 帧头（未填充）：SOF+ID11+RRS(0)+IDE(0)+FDF(1)+res(0)+BRS(1)+ESI(0)+DLC
        head = ([0] + _msb(id11, 11) + [0, 0] + [1, 0, 1, 0] + _msb(dlc, 4)
                + [b for byte in data for b in _msb(byte, 8)])
        brs_raw_idx = 16                       # head 中 BRS 位下标
        # 手工 5 连同填充（填充域 = SOF..数据末位），记录填充位位置
        stuffed, pos, run_bit, run_len = [], [], -1, 0
        for b in head:
            if run_len == 5:
                pos.append(len(stuffed))
                sb = 1 - run_bit
                stuffed.append(sb)
                run_bit, run_len = sb, 1
            stuffed.append(b)
            run_bit, run_len = (run_bit, run_len + 1) if b == run_bit else (b, 1)
        if run_len == 5:                       # 数据末 5 连同 → SBC 前仍需填充位
            pos.append(len(stuffed))
            stuffed.append(1 - run_bit)
        stuff_count = len(stuffed) - len(head)
        assert stuff_count >= 3, "构造载荷应产生多颗动态填充位"

        # CRC-17 覆盖含填充位的线码流（SOF..数据末位，含尾随填充位）
        crc = _crc17_division(stuffed)
        # SBC：3 位格雷码（计数值 mod 8）+ 偶校验位
        c = stuff_count % 8
        b2, b1, b0 = (c >> 2) & 1, (c >> 1) & 1, c & 1
        field = [b2, b2 ^ b1, b1 ^ b0, b0] + _msb(crc, 17)
        # 固定填充：每 4 位域位后 + 末位后各一颗，取反前位（共 ceil(21/4)=6 颗）
        fixed: list[int] = []
        for i, b in enumerate(field, 1):
            fixed.append(b)
            if i % 4 == 0 or i == len(field):
                fixed.append(1 - b)
        assert len(fixed) == 21 + 6

        # 位速率标注：SOF..BRS 仲裁速率；ESI..CRC 定界符数据速率；ACK 起仲裁速率
        pos_set = set(pos)
        tagged: list[tuple[int, str]] = []
        ri = 0
        for si, b in enumerate(stuffed):
            tagged.append((b, "d" if ri > brs_raw_idx else "a"))
            if si not in pos_set:
                ri += 1
        tagged += [(b, "d") for b in fixed]           # SBC+CRC+固定填充：数据相
        tagged += [(1, "d"), (0, "a"), (1, "a")] + [(1, "a")] * 7   # 定界/ACK/EOF

        bt_a, bt_d = 2e-6, 4e-7                       # 500k / 2.5M
        segs, cur, t = [], 1, 8 * bt_a                # 前导空闲（仲裁速率）
        for b, ph in tagged:
            if b != cur:                              # 沿记在位元起点
                cur = b
                segs.append((t, cur))
            t += bt_d if ph == "d" else bt_a
        wave = DigitalWave.from_segments(("CAN",), 1, segs, t_end=t + bt_a)
        (f,) = frames(run_can(wave, baud=500e3, data_baud=2.5e6))
        assert f.fd and f.brs and not f.esi
        assert (f.identifier, f.dlc) == (id11, dlc)
        assert f.data_bytes == data and f.acked and f.crc_ok and not f.errors


def test_cf10_fd_stuff_error_aborts_and_resyncs_to_arbitration_rate():
    """CF10：FD 帧 stuff_error（撤掉首个填充位，载荷构造保证其落在 BRS 数据
    相）→ 帧作废（stuff，ID 已解出 → frame 事件），解码器 reset_rate 回仲裁
    位时间 → 后续经典帧零误差恢复。"""
    pkts = [{"id": 0x123, "fdf": True, "brs": True, "dlc": 9,
             "data": [0x00] * 6 + [0xFF] * 3 + [0x00] * 3, "stuff_error": True},
            {"id": 0x2A3, "dlc": 2, "data": [0x5A, 0xA5]}]
    frs = frames(run_can(encode_can(pkts, baud=500e3, data_baud=2e6),
                         baud=500e3, data_baud=2e6))
    assert len(frs) == 2
    assert frs[0].fd and frs[0].identifier == 0x123 and "stuff" in frs[0].errors
    assert frs[0].acked is False and frs[0].crc_ok is False   # 帧未走完
    assert frs[1].identifier == 0x2A3 and not frs[1].errors   # 作废后恢复
