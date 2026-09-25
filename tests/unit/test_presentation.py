"""呈现注册表测试（ADR-013）：注册/重复注册/fallback/CSV 并集不变量/预览并集。

并集成员清单全部派生自注册表互证（ADR-026）：此前三处字面量协议/列/kind
快照是四轮协议任务（ethernet/a429/tcpip/smbus）适配度报告 §3.1 的同源合并
冲突面——现以结构不变量 + 合成协议自证（test_new_protocol_needs_zero_test_
changes）替代，新增协议零测试改动。
"""

import pytest

from decodehub.decode import presentation as ps
from decodehub.decode.events import (DecodeReport, DecodedEvent, I2cEvent,
                                     UartEvent)
from decodehub.decode.presentation import (Presentation, all_preview_kinds,
                                           presentation_of,
                                           register_presentation)
from decodehub.render.format import _csv_union_columns, events_markdown, report_csv_rows
from synth_protocol import synthetic_protocol  # noqa: F401  fixture 导入即生效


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


def _assert_presentations_invariants(extra=None) -> None:
    """呈现注册表结构不变量：协议字典序、fields 恒在尾、与插件注册表互证。

    `extra` 供自证测试注入合成协议描述符（真实协议的描述符来自目录扫描）。
    """
    from decodehub.decode.plugins import load_plugins

    protos = [p.protocol for p in ps.all_presentations()]
    assert protos[:-1] == sorted(protos[:-1])  # 族并集序 = 协议名字典序（ADR-026）
    assert protos[-1] == "fields"            # fields 恒在尾（ADR-016 CSV 契约）
    assert set(protos) - {"fields"} == {d.protocol for d in load_plugins(extra)}
    assert protos[:-1]                       # 协议族非空：防注册链被静默破坏


def _assert_csv_union_invariants() -> None:
    """CSV 并集列结构不变量：族按字典序分块、族内新列序保持、fields 三列恒在尾。

    跨族共用列（如 uart/i2c/downlink 的 value_or_address）归先注册族的首现
    位置，不破坏分块。表头公共列前缀与 schema_version 尾列同为格式契约。
    """
    cols = _csv_union_columns()
    presentations = ps.all_presentations()
    seen: set[str] = set()
    pos = 0
    for p in presentations:
        block = [name for name, _fn in p.csv_columns if name not in seen]
        seen.update(block)
        assert cols[pos:pos + len(block)] == block, f"{p.protocol} 列块错位"
        pos += len(block)
    assert pos == len(cols)                  # 并集恰好由各族新列块拼成
    assert len(set(cols)) == len(cols)       # 并集内无重名
    fields_cols = [n for n, _fn
                   in next(p for p in presentations if p.protocol == "fields")
                   .csv_columns]
    assert cols[-len(fields_cols):] == fields_cols  # fields 三列恒在尾（ADR-016）
    header = report_csv_rows(DecodeReport(protocol="x", params={}, events=[]))
    first = header.splitlines()[0]
    assert first.startswith("idx,t_start,t_end,duration_s,kind,label,ann_class,errors,")
    assert first.endswith(",schema_version")


def _assert_preview_union_invariants() -> None:
    """预览并集结构不变量：族按字典序去重拼接、与注册表一致、fields 恒在尾。"""
    kinds = all_preview_kinds()
    presentations = ps.all_presentations()
    families = [k.split(".")[0] for k in kinds]
    runs = [f for i, f in enumerate(families) if i == 0 or families[i - 1] != f]
    assert runs[:-1] == sorted(runs[:-1])    # 族按字典序出现（ADR-026 确定序）
    assert runs[-1] == "fields"              # fields 呈现最后注册，恒在尾
    assert len(set(kinds)) == len(kinds)     # 并集去重
    assert set(kinds) == {k for p in presentations for k in p.preview_kinds}
    fields_kinds = next(
        p for p in presentations if p.protocol == "fields").preview_kinds
    assert kinds and kinds[-len(fields_kinds):] == tuple(fields_kinds)


def test_protocol_presentations_registered_on_import():
    """导入 decode 包即完成注册（同 registry 先例）；族前缀匹配。

    协议成员清单派生自注册表互证（见 _assert_presentations_invariants），
    此处另以最小 kind 探针守护族前缀匹配机制本身。
    """
    _assert_presentations_invariants()
    for kind, proto in [("uart.frame", "uart"), ("i2c.transfer", "i2c"),
                        ("fields.split", "fields")]:
        assert presentation_of(kind).protocol == proto
    assert presentation_of("nosuch.kind") is None


def test_duplicate_registration_raises(clean_registry):
    register_presentation(Presentation(protocol="custom", kind_cn={}))
    with pytest.raises(ValueError, match="重复注册"):
        register_presentation(Presentation(protocol="uart", kind_cn={}))
    with pytest.raises(ValueError, match="重复注册"):
        register_presentation(Presentation(protocol="custom", kind_cn={}))


def test_cross_family_column_collision_raises(clean_registry):
    """跨族 CSV 列撞名在注册期报错（先到先得静默让位已废除——docs/44 附A 头号坑）。"""
    register_presentation(Presentation(
        protocol="custom", kind_cn={},
        csv_columns=(("unique_a", lambda ev: 1),)))
    with pytest.raises(ValueError, match="撞名"):
        register_presentation(Presentation(
            protocol="other", kind_cn={},
            csv_columns=(("unique_a", lambda ev: 2),)))          # 与 custom 撞名
    with pytest.raises(ValueError, match="撞名"):
        register_presentation(Presentation(
            protocol="third", kind_cn={},
            csv_columns=(("value_or_address", lambda ev: 3),)))  # 与既有族 uart 撞名


def test_same_semantics_shared_column_declared_passes(clean_registry):
    """同语义共用列经 shared_csv_columns 显式声明后合法；并集内仍只占一列。"""
    register_presentation(Presentation(
        protocol="custom", kind_cn={},
        csv_columns=(("value_or_address", lambda ev: 1),),
        shared_csv_columns=("value_or_address",)))
    register_presentation(Presentation(
        protocol="other", kind_cn={},
        csv_columns=(("other_unique", lambda ev: 2),
                     ("value_or_address", lambda ev: 3)),
        shared_csv_columns=("value_or_address",)))
    cols = _csv_union_columns()
    assert cols.count("value_or_address") == 1  # 并集内仍只占一列（首现位次）
    assert "other_unique" in cols
    with pytest.raises(ValueError, match="撞名"):  # 未声明的再撞名依旧报错
        register_presentation(Presentation(
            protocol="third", kind_cn={},
            csv_columns=(("value_or_address", lambda ev: 4),)))


def test_shared_declaration_must_cover_own_columns(clean_registry):
    """shared_csv_columns 声明不属于本族 csv_columns 的列 → ValueError（防手误）。"""
    with pytest.raises(ValueError, match="shared_csv_columns"):
        register_presentation(Presentation(
            protocol="custom", kind_cn={},
            csv_columns=(("unique_b", lambda ev: 1),),
            shared_csv_columns=("not_declared",)))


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


def test_csv_header_union_invariants():
    """并集列序不变量（原全量字面量快照已派生化，见模块 docstring）。"""
    _assert_csv_union_invariants()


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


def test_all_preview_kinds_union_ordered_by_protocol():
    """预览并集不变量（原全量字面量快照已派生化，见模块 docstring）。"""
    _assert_preview_union_invariants()


def test_new_protocol_needs_zero_test_changes(synthetic_protocol):
    """ADR-026 自证：临时注册一个假协议，本文件全部派生断言零改动继续成立，
    且新族的专有列与预览 kind 自动进入并集——新增协议不再触碰本文件。"""
    from decodehub.decode.plugins import PluginDescriptor

    synth = synthetic_protocol
    desc = PluginDescriptor(protocol=synth.protocol, module=__name__,
                            node_type=synth.node_type)
    _assert_presentations_invariants(extra=[desc])
    _assert_csv_union_invariants()
    _assert_preview_union_invariants()
    protos = [p.protocol for p in ps.all_presentations()]
    assert synth.protocol in protos                      # 字典序位次自动就位
    assert protos[-1] == "fields"                        # fields 仍恒在尾
    assert synth.csv_column in _csv_union_columns()
    assert synth.kind in all_preview_kinds()


def test_default_detail_is_label():
    p = Presentation(protocol="z")
    assert p.detail_fn(_ev("z.k", "原样")) == "原样"
    assert p.plot_family is True and p.csv_columns == () and p.preview_kinds == ()
