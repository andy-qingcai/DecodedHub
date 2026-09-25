"""呈现注册表测试（ADR-013）：注册/重复注册/fallback/CSV 并集序/预览并集。"""

import pytest

from decodehub.decode import presentation as ps
from decodehub.decode.events import (DecodeReport, DecodedEvent, I2cEvent,
                                     UartEvent)
from decodehub.decode.presentation import (Presentation, all_preview_kinds,
                                           presentation_of,
                                           register_presentation)
from decodehub.render.format import _csv_union_columns, events_markdown, report_csv_rows


@pytest.fixture
def clean_registry():
    """注册表快照恢复：测试注册的协议不泄漏到其他用例。"""
    saved = dict(ps._PRESENTATIONS)
    yield
    ps._PRESENTATIONS.clear()
    ps._PRESENTATIONS.update(saved)


def _ev(kind, label, **kw):
    base = dict(kind=kind, t_start=0.0, t_end=1e-4, label=label)
    base.update(kw)
    return DecodedEvent(**base)


def test_protocol_presentations_registered_on_import():
    """导入 decode 包即完成注册（同 registry 先例）；族前缀匹配。

    列序 = 协议名字典序、fields 恒在尾（ADR-026：与插件发现/导入链解耦）。
    """
    protos = [p.protocol for p in ps.all_presentations()]
    assert protos == sorted(["uart", "i2c", "spi", "uplink", "downlink", "i3c",
                             "a429", "avsbus", "swd", "can", "emmc", "ethernet",
                             "ipv4", "jtag", "lin", "mdio", "onewire", "sdio",
                             "smbus", "i2s", "tcp", "udp", "usb11", "ws2812"]) + ["fields"]
    for kind, proto in [("uart.frame", "uart"), ("uart.warn", "uart"),
                        ("i2c.transfer", "i2c"), ("i2c.addr", "i2c"),
                        ("spi.word", "spi"), ("uplink.frame", "uplink"),
                        ("downlink.packet", "downlink"), ("downlink.warn", "downlink"),
                        ("fields.split", "fields")]:
        assert presentation_of(kind).protocol == proto
    assert presentation_of("nosuch.kind") is None


def test_duplicate_registration_raises(clean_registry):
    register_presentation(Presentation(protocol="custom", kind_cn={}))
    with pytest.raises(ValueError, match="重复注册"):
        register_presentation(Presentation(protocol="uart", kind_cn={}))
    with pytest.raises(ValueError, match="重复注册"):
        register_presentation(Presentation(protocol="custom", kind_cn={}))


def test_markdown_registered_and_fallback():
    """注册 kind → 中文名 + 内容列；未注册 kind → 原文 + label（现状 fallback）。"""
    evs = [
        UartEvent(kind="uart.frame", t_start=0.0, t_end=1e-4, label="8N1", value=0x41),
        UartEvent(kind="uart.made-up", t_start=1e-4, t_end=2e-4, label="未登记 kind"),
        DecodedEvent(kind="mystery.thing", t_start=2e-4, t_end=3e-4, label="未知协议事件"),
    ]
    table = events_markdown(evs)
    assert "| 1 | 0 ns | 100 µs | UART | 8N1 'A' | OK |" in table
    assert "| 2 | 100 µs | 100 µs | uart.made-up | 未登记 kind | OK |" in table  # 族注册但 kind 未登记 → 原文
    assert "| 3 | 200 µs | 100 µs | mystery.thing | 未知协议事件 | OK |" in table  # 完全未注册 → 原文 + label


def test_csv_header_union_matches_current_order():
    """并集列序 = 协议名字典序（fields 三列恒在尾，ADR-026）：avsbus → can →
    downlink → emmc → i2c → i2s → i3c → jtag → lin → mdio → onewire → sdio →
    spi → swd → uart → uplink，族内同名列先到先得去重。"""
    cols = _csv_union_columns()
    assert cols == [
        # a429
        "label_oct", "sdi", "data19", "ssm", "par",
        # avsbus
        "command", "cmd_data_type", "select", "cmd_data", "slave_ack",
        "status_resp", "crc", "raw_mdata", "raw_sdata",
        # can
        "identifier", "remote", "dlc", "brs", "acked", "data_hex",
        # downlink（value_or_address 列名与 uart/i2c 共用，在此首现）
        "value_or_address", "fc_hz", "slot", "frame", "confidence",
        # emmc
        "cmd_index", "arg", "resp_word", "bus_width", "blk_bytes", "blk_hex",
        "wr_status",
        # ethernet
        "dst_mac", "src_mac", "etype", "vid", "llc", "frame_len", "padded",
        "eth_data_hex",
        # i2c
        "read", "data_bytes", "acks",
        # i2s（word_bits 与 spi 共用，在此首现）
        "channel", "value", "word_bits", "slot_bits",
        # i3c
        "mode", "parity", "t_bits", "ccc", "ccc_name", "pid", "bcr", "dcr",
        # ipv4（ip_ 前缀，全并集独特）
        "ip_version", "ip_src", "ip_dst", "ip_proto", "ip_ttl", "ip_id",
        "ip_len", "ip_frag", "ip_data_hex",
        # jtag
        "jtag_reg", "shift_len", "tdi_val", "tdo_val", "tdi_bits", "tdo_bits",
        # lin（专有列 lin_ 前缀保证并集唯一）
        "lin_id", "lin_pid", "lin_parity", "lin_data", "lin_enhanced",
        # mdio（全列 mdio_ 前缀，全并集独特）
        "mdio_op", "mdio_phyad", "mdio_regad", "mdio_prtad", "mdio_devad",
        "mdio_data", "mdio_ta", "mdio_preamble",
        # onewire
        "onewire_dir", "onewire_value", "onewire_rom", "onewire_presence",
        # sdio（cmd_index 与 emmc 共用，归先注册的 emmc；argument 在此首现）
        "argument", "resp_type", "rca", "flags", "crc_ok", "payload_hex",
        # smbus（全列 smbus_ 前缀，全并集独特）
        "smbus_op", "smbus_addr", "smbus_cmd", "smbus_pec", "smbus_data_hex",
        # spi
        "mosi", "miso",
        # swd
        "apndp", "rnw", "addr", "ack", "data",
        # tcp（tcp_ 前缀，全并集独特）
        "tcp_endpoints", "tcp_sport", "tcp_dport", "tcp_seq", "tcp_ackn",
        "tcp_flags", "tcp_win", "tcp_data_hex",
        # udp（udp_ 前缀，全并集独特）
        "udp_sport", "udp_dport", "udp_len", "udp_csum", "udp_data_hex",
        # uplink
        "pream_ok",
        # usb11（usb_ 前缀，全并集独特）
        "usb_pid", "usb_addr", "usb_endp", "usb_frame", "usb_data", "usb_crc",
        # ws2812
        "ws2812_index", "ws2812_r", "ws2812_g", "ws2812_b", "ws2812_w",
        "ws2812_bits",
        # fields 恒在尾（ADR-016）
        "fields", "source_kind", "spec",
    ]
    header = report_csv_rows(DecodeReport(protocol="x", params={}, events=[]))
    first = header.splitlines()[0]
    assert first.startswith("idx,t_start,t_end,duration_s,kind,label,ann_class,errors,")
    assert first.endswith(",fields,source_kind,spec,schema_version")


def test_csv_rows_fill_only_own_protocol_columns():
    """行内只填本族列（按列名取索引断言，对列序演化免疫）。"""
    rep = DecodeReport(protocol="mix", params={}, events=[
        UartEvent(kind="uart.frame", t_start=0.0, t_end=1e-4, label="F", value=0x41),
        I2cEvent(kind="i2c.transfer", t_start=1e-4, t_end=2e-4, label="W",
                 address=0x51, read=False, data_bytes=[0x12, 0x34], acks=[True, False]),
    ])
    rows = report_csv_rows(rep).strip().splitlines()
    assert len(rows) == 3
    header = rows[0].split(",")
    idx = {name: i for i, name in enumerate(header)}
    base = {"idx", "t_start", "t_end", "duration_s", "kind", "label",
            "ann_class", "errors", "schema_version"}
    uart = rows[1].split(",")
    assert uart[idx["value_or_address"]] == "65"
    assert all(uart[i] == "" for name, i in idx.items()
               if name not in base | {"value_or_address"})
    assert uart[-1] == "1.0"
    i2c = rows[2].split(",")
    assert (i2c[idx["value_or_address"]], i2c[idx["read"]],
            i2c[idx["data_bytes"]], i2c[idx["acks"]]) == ("81", "False", "12 34", "AN")
    assert all(i2c[i] == "" for name, i in idx.items()
               if name not in base | {"value_or_address", "read", "data_bytes", "acks"})
    assert i2c[-1] == "1.0"


def test_csv_rejects_unregistered_kind_instead_of_silent_fallback():
    report = DecodeReport(protocol="x", params={}, events=[
        DecodedEvent(kind="mystery.x", t_start=0.0, t_end=1e-4, label="M"),
    ])
    with pytest.raises(ValueError, match="kind"):
        report_csv_rows(report)


def test_all_preview_kinds_union_contains_downlink():
    kinds = all_preview_kinds()
    # 并集序 = 协议名字典序（ADR-026），fields.split 恒在尾
    assert kinds[:-1] == ("a429.word",
                          "avsbus.frame", "avsbus.warn", "avsbus.resync",
                          "can.frame",
                          "downlink.packet", "emmc.cmd", "emmc.resp", "emmc.data",
                          "ethernet.frame",
                          "i2c.transfer", "i2c.addr",
                          "i2s.word",
                          "i3c.transfer", "i3c.addr", "i3c.ccc", "i3c.daa",
                          "ipv4.packet",
                          "jtag.reset", "jtag.ir_scan", "jtag.dr_scan",
                          "lin.frame",
                          "mdio.transfer",
                          "onewire.reset", "onewire.byte", "onewire.rom",
                          "sdio.command", "sdio.response",
                          "smbus.transaction",
                          "spi.transfer", "spi.word",
                          "swd.transfer", "swd.reset",
                          "tcp.segment", "tcp.flow",
                          "uart.frame",
                          "udp.datagram",
                          "uplink.frame",
                          "usb11.token", "usb11.sof", "usb11.data",
                          "usb11.handshake",
                          "ws2812.pixel")
    assert kinds[-1] == "fields.split"


def test_default_detail_is_label():
    p = Presentation(protocol="z")
    assert p.detail_fn(_ev("z.k", "原样")) == "原样"
    assert p.plot_family is True and p.csv_columns == () and p.preview_kinds == ()
