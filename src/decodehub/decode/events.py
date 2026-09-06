"""解码事件模型（发布语言，呈现层只读消费）。

本模块只承载**跨协议基座**：DecodedEvent 基类与 DecodeReport。各协议的
事件类型在 ``protocols/<p>/events.py`` 就地定义（ADR-026）；旧导入路径
``decodehub.decode.events.<Xxx>Event`` 经模块 __getattr__ 惰性转发，兼容
既有调用方，且新协议自动可达、无需回改本文件。

解码错误是事件字段而非异常（ADR-004）。所有事件全局时间有序（Saleae 不变量）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .schema import EVENT_SCHEMA_VERSION, REPORT_SCHEMA_VERSION, validate_event


@dataclass
class DecodedEvent:
    kind: str
    t_start: float
    t_end: float
    label: str
    errors: list[str] = field(default_factory=list)
    ann_class: str = "data"  # start/stop/data/ack/warn/err
    schema_version: str = field(default=EVENT_SCHEMA_VERSION, kw_only=True)

    def to_dict(self) -> dict:
        validate_event(self)
        return asdict(self)


@dataclass
class DecodeReport:
    protocol: str
    params: dict
    events: list[DecodedEvent]
    node_id: str = ""
    wall_ms: float = 0.0
    schema_version: str = field(default=REPORT_SCHEMA_VERSION, kw_only=True)

    def counts(self) -> dict:
        by_kind: dict[str, int] = {}
        n_err = 0
        for ev in self.events:
            by_kind[ev.kind] = by_kind.get(ev.kind, 0) + 1
            n_err += len(ev.errors)
        return {"total": len(self.events), "by_kind": by_kind, "errors": n_err}

    def to_json(self) -> dict:
        if self.schema_version != REPORT_SCHEMA_VERSION:
            raise ValueError(
                f"报告 schema_version={self.schema_version!r} 不兼容；"
                f"当前为 {REPORT_SCHEMA_VERSION!r}"
            )
        return {
            "schema_version": self.schema_version,
            "protocol": self.protocol,
            "params": self.params,
            "counts": self.counts(),
            "node_id": self.node_id,
            "wall_ms": round(self.wall_ms, 3),
            "events": [e.to_dict() for e in self.events],
        }


def __getattr__(name: str):
    """协议事件类惰性转发（真身在 protocols/<p>/events.py，ADR-026）。"""
    if name.endswith("Event"):
        from .plugins import resolve_protocol_symbol

        obj = resolve_protocol_symbol(name)
        if obj is not None:
            return obj
    raise AttributeError(
        f"{__name__!r} 无属性 {name!r}（协议事件类在 protocols/<p>/events.py）"
    )
