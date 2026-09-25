"""呈现注册表：protocol 族 → 表格/CSV/时序图呈现约定（ADR-013）。

render 只依赖 DecodedEvent 基础字段与本注册表——协议特化的中文名、内容列、
CSV 专有列在协议侧注册（protocols/<p>/present.py），render/app 零改动
（仿 registry.py 先例；导入 decode 包即触发全部注册）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .schema import register_event_fields, register_kinds

_PRESENTATIONS: dict[str, Presentation] = {}


def _label_detail(ev: Any) -> str:
    """默认内容列：label 原文（未注册 detail_fn 时）。"""
    return ev.label


def ascii_byte(byte: int) -> str:
    """字节 → 可打印 ASCII 字符；不可打印显示 '·'（各协议 detail_fn 共用）。"""
    c = chr(byte)
    return c if c.isprintable() and 32 <= byte < 127 else "·"


@dataclass(frozen=True)
class Presentation:
    """一个协议族（kind 前缀）的呈现约定。"""

    protocol: str                                        # 族前缀，如 "uart"
    kind_cn: Mapping[str, str] = field(default_factory=dict)  # kind → 中文短名
    detail_fn: Callable[[Any], str] = _label_detail      # 事件 → 表格"内容"列
    csv_columns: tuple[tuple[str, Callable], ...] = ()   # 协议专有 CSV 列 (列名, 取值fn)
    event_fields: tuple[str, ...] = ()                    # 事件扩展字段 schema
    plot_family: bool = True                             # timing_plot 是否画该族 span
    preview_kinds: tuple[str, ...] = ()                  # run_decode 摘要包含的 kind
    # 与他族**同语义共用**的 CSV 列名（显式声明；如 i2c/i3c 的 read、i2s/spi 的
    # word_bits）。未声明共用的跨族撞名列在注册期报错（先到先得静默让位已废除）。
    shared_csv_columns: tuple[str, ...] = ()


def _csv_column_owner(name: str) -> str | None:
    """列名 → 已注册族（单一权威 = _PRESENTATIONS，无需第二份全局状态）。"""
    for p in _PRESENTATIONS.values():
        if any(n == name for n, _fn in p.csv_columns):
            return p.protocol
    return None


def register_presentation(p: Presentation) -> None:
    """注册一个协议族的呈现约定；重复 protocol 或跨族 CSV 列撞名抛 ValueError。

    CSV 专有列名在全协议并集内必须独特：撞名（先注册方占列、后注册方数据
    静默混入他族表头）自本版起在注册期报错；与他族共用的**同语义**列须在
    `shared_csv_columns` 显式声明（并集内仍只占一列，位置归先注册族）。
    """
    if p.protocol in _PRESENTATIONS:
        raise ValueError(f"协议呈现重复注册: {p.protocol}")
    own = {name for name, _fn in p.csv_columns}
    unknown_shared = set(p.shared_csv_columns) - own
    if unknown_shared:
        raise ValueError(
            f"协议 {p.protocol} 的 shared_csv_columns 声明了不属于本族 csv_columns "
            f"的列: {sorted(unknown_shared)}")
    for name in sorted(own):
        owner = _csv_column_owner(name)
        if owner is not None and owner != p.protocol \
                and name not in p.shared_csv_columns:
            raise ValueError(
                f"协议 {p.protocol} 的 CSV 列名 {name!r} 与已注册协议 {owner} 撞名"
                f"（静默混入他族表头已废除）；"
                f"请换全并集独特的名字（惯例：协议语义前缀），"
                f"同语义共用列则在 shared_csv_columns 显式声明")
    register_kinds(p.kind_cn)
    fields = list(p.event_fields)
    fields.extend(name for name, _fn in p.csv_columns if name not in fields)
    register_event_fields(p.protocol, fields)
    _PRESENTATIONS[p.protocol] = p


def presentation_of(kind: str) -> Presentation | None:
    """kind → 所属协议族的约定（kind.split(".")[0] == protocol）；未注册返回 None。"""
    return _PRESENTATIONS.get(kind.split(".")[0])


def all_presentations() -> tuple[Presentation, ...]:
    """全部已注册约定，按协议名字典序、fields 恒在尾（ADR-026）。

    并集列序与插件发现/包导入链彻底解耦：顺序是协议名的纯函数，
    跨平台、跨加载序确定；新增协议族在其名字典序位置插入专有列。
    """
    return tuple(sorted(_PRESENTATIONS.values(),
                        key=lambda p: (p.protocol == "fields", p.protocol)))


def all_preview_kinds() -> tuple[str, ...]:
    """全部协议 preview_kinds 的并集（all_presentations 顺序去重）。"""
    out: list[str] = []
    for p in all_presentations():
        for k in p.preview_kinds:
            if k not in out:
                out.append(k)
    return tuple(out)
