"""性能度量层（ADR-028）：解码事件的可配置时间统计（纯函数核心，协议无关）。

定位：在"解码"之上的**报告层**分析——输入一份报告的事件列表（``DecodedEvent``）
+ 指标声明，输出纯结果结构（含 ``schema_version``）。不 import 任何具体协议
模块（事件 kind 是精确匹配的字符串，SPI 的 ``spi.transfer`` 与本模块零耦合），
也不感知会话/图/配置文件——挂载点（config/runner/diff/MCP）都只是它的调用方。

三种度量的精确定义（语义钉死，ADR-028 §决策）：

- ``first_after``：对每个 from 事件 f，在窗口内找 ``t_start >= f.t_start`` 的
  **第一个** to 事件，值 = ``to.t_start - f.t_start``。窗口 ``inside`` = to 须落在
  ``[f.t_start, f.t_end]``（闭区间）；``open`` = 到下一个 from 事件为止，即
  ``[f.t_start, 下一个 from.t_start)``（半开区间；最后一个 from 无上界）。
  窗口内无 to → 计入 ``unmatched``（诚实计数，不造数）。匹配不消耗 to 事件
  ——一个 to 可被多个指标引用。
- ``duration``：每个 from 事件的 ``t_end - t_start``。
- ``gap``：按 (t_start, t_end) 排序的相邻 from 事件，值 = ``t[i+1].t_start - t[i].t_end``；
  n<2 时指标为空（stats.n=0）。

统计在秒内计算，输出按 ``unit`` 换算；p95 用 nearest-rank 定义
（升序第 ``ceil(0.95*n)`` 个，索引 ``ceil(0.95*n)-1``）。
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import dataclass

from ..shared.errors import ConfigError
from .events import DecodedEvent

PERF_SCHEMA_VERSION = "1.0"

METRIC_MODES = ("first_after", "duration", "gap")
METRIC_WINDOWS = ("inside", "open")
METRIC_UNITS = ("us", "ms", "s")

# 1 个输出单位对应的秒数（内部一律秒；输出值 = 秒 / 该系数）
_UNIT_IN_SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1.0}


@dataclass
class MetricSpec:
    """一个指标的声明（toml ``[runs.X.perf.metrics.<名>]`` / MCP metrics 项同构）。"""

    name: str
    from_kind: str
    mode: str                       # first_after | duration | gap
    to_kind: str | None = None      # 仅 first_after；duration/gap 必须 None
    window: str = "inside"          # 仅 first_after
    unit: str = "us"                # 输出单位（内部一律秒）

    def to_dict(self) -> dict:
        d = {"from": self.from_kind, "mode": self.mode, "unit": self.unit}
        if self.mode == "first_after":
            d["to"] = self.to_kind
            d["window"] = self.window
        return d


def parse_metric_spec(name: str, raw: dict, where: str = "metrics") -> MetricSpec:
    """声明 dict → MetricSpec（严格校验；声明期错误一律 ConfigError fail fast）。

    toml 与 MCP 工具参数共用同一份校验（单一权威），拒绝项：未知键、非法
    mode/window/unit、族通配（``族.*`` 明确不支持）、first_after 缺 to /
    from==to、duration|gap 多写 to 或 window。
    """
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}.{name}: 必须是表（got {type(raw).__name__}）")
    known = {"from", "to", "mode", "window", "unit"}
    for k in raw:
        if k not in known:
            raise ConfigError(
                f"{where}.{name}: 未知字段 {k!r}（可用: {sorted(known)}）——多半是拼写错误")
    mode = raw.get("mode")
    if mode not in METRIC_MODES:
        raise ConfigError(
            f"{where}.{name}: mode 必须是 {list(METRIC_MODES)} 之一，实际为 {mode!r}")
    from_kind = raw.get("from")
    if not isinstance(from_kind, str) or not from_kind:
        raise ConfigError(f"{where}.{name}: 缺少必填字段 from（起点事件 kind）")
    to_kind = raw.get("to")
    if to_kind is not None and (not isinstance(to_kind, str) or not to_kind):
        raise ConfigError(f"{where}.{name}: to 必须是非空字符串，实际为 {to_kind!r}")
    for field, v in (("from", from_kind), ("to", to_kind)):
        if v is not None and "*" in v:
            raise ConfigError(
                f"{where}.{name}: {field}={v!r} 含通配符——v1 仅支持精确 kind 匹配"
                f"（族通配明确不做，ADR-028 拒绝项）")
    if mode == "first_after":
        if not to_kind:
            raise ConfigError(f"{where}.{name}: mode=first_after 必须给 to（终点事件 kind）")
        if to_kind == from_kind:
            raise ConfigError(
                f"{where}.{name}: from 与 to 不得为同一 kind（{from_kind!r}）——"
                f"first_after 的 from==to 是配置错误；要量事件长度请用 mode=\"duration\"")
    else:
        if to_kind is not None:
            raise ConfigError(
                f"{where}.{name}: mode={mode} 只度量 from 事件自身，必须省略 to")
    window = raw.get("window", "inside")
    if window != "inside" or "window" in raw:
        if mode != "first_after":
            raise ConfigError(
                f"{where}.{name}: window 是 first_after 专用字段，mode={mode} 必须省略")
        if window not in METRIC_WINDOWS:
            raise ConfigError(
                f"{where}.{name}: window 必须是 {list(METRIC_WINDOWS)} 之一，实际为 {window!r}")
    unit = raw.get("unit", "us")
    if unit not in METRIC_UNITS:
        raise ConfigError(
            f"{where}.{name}: unit 必须是 {list(METRIC_UNITS)} 之一，实际为 {unit!r}")
    return MetricSpec(name=name, from_kind=from_kind, mode=mode,
                      to_kind=to_kind if mode == "first_after" else None,
                      window=window, unit=unit)


# ------------------------------------------------------------- 纯函数计算 ---

def event_from_dict(d: dict) -> DecodedEvent:
    """decoded.json 事件 dict → 基座 DecodedEvent（perf 只消费 kind/t/label）。

    协议专属扩展字段不在基座上，也不参与任何度量；跳过 sink 沿用旧产物时
    （runner 增量拼接）由本函数还原度量所需的输入。
    """
    return DecodedEvent(
        kind=str(d.get("kind", "")),
        t_start=float(d.get("t_start", 0.0)),
        t_end=float(d.get("t_end", 0.0)),
        label=str(d.get("label", "")),
        errors=[str(e) for e in (d.get("errors") or [])],
        ann_class=str(d.get("ann_class", "data")),
    )


def _sig(v: float) -> float:
    """9 位有效数字的确定性舍入（清洗浮点尘埃，perf.json 可 diff）。"""
    return float(f"{v:.9g}")


def _convert(seconds: float, unit: str) -> float:
    return _sig(seconds / _UNIT_IN_SECONDS[unit])


def _stats(values_s: list[float], unit: str, unmatched: int) -> dict:
    """秒内样本 → 输出单位的统计块。n=0 时数值字段为 None（空指标如实呈现）。"""
    n = len(values_s)
    if n == 0:
        return {"n": 0, "unmatched": unmatched, "min": None, "max": None,
                "mean": None, "median": None, "p95": None}
    s = sorted(values_s)
    p95_idx = max(0, math.ceil(0.95 * n) - 1)  # nearest-rank（ADR-028 钉死）
    return {
        "n": n,
        "unmatched": unmatched,
        "min": _convert(s[0], unit),
        "max": _convert(s[-1], unit),
        "mean": _convert(sum(s) / n, unit),
        "median": _convert(_median(s), unit),
        "p95": _convert(s[p95_idx], unit),
    }


def _median(s: list[float]) -> float:
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def compute_metric(events: list[DecodedEvent], spec: MetricSpec) -> dict:
    """一份报告的事件列表 + 一个指标声明 → 纯结果结构（perf.json 的 metrics 项）。

    events 只要求带 kind/t_start/t_end/label 属性；内部先按 (t_start, t_end)
    排序，保证 instances 顺序确定。
    """
    evs = sorted(events, key=lambda e: (e.t_start, e.t_end))
    froms = [e for e in evs if e.kind == spec.from_kind]
    instances: list[dict] = []
    values_s: list[float] = []
    unmatched = 0

    if spec.mode == "duration":
        for f in froms:
            v = f.t_end - f.t_start
            values_s.append(v)
            instances.append({"t": _sig(f.t_start), "value": _convert(v, spec.unit),
                              "from_label": f.label, "to_label": None})
    elif spec.mode == "gap":
        for a, b in zip(froms, froms[1:]):
            v = b.t_start - a.t_end
            values_s.append(v)
            instances.append({"t": _sig(a.t_start), "value": _convert(v, spec.unit),
                              "from_label": a.label, "to_label": b.label})
    else:  # first_after
        tos = [e for e in evs if e.kind == spec.to_kind]
        to_starts = [e.t_start for e in tos]

        for i, f in enumerate(froms):
            j = bisect.bisect_left(to_starts, f.t_start)
            hit = None
            if j < len(tos):
                t = tos[j].t_start
                if spec.window == "inside":
                    if t <= f.t_end:
                        hit = tos[j]
                else:  # open：上界 = 下一个 from 事件的 t_start（半开区间；末尾无上界）
                    nxt = froms[i + 1].t_start if i + 1 < len(froms) else math.inf
                    if t < nxt:
                        hit = tos[j]
            if hit is None:
                unmatched += 1
                continue
            v = hit.t_start - f.t_start
            values_s.append(v)
            instances.append({"t": _sig(f.t_start), "value": _convert(v, spec.unit),
                              "from_label": f.label, "to_label": hit.label})

    out = {
        "name": spec.name,
        "mode": spec.mode,
        "unit": spec.unit,
        "from": spec.from_kind,
        "to": spec.to_kind,
        "stats": _stats(values_s, spec.unit, unmatched),
        "instances": instances,
    }
    if spec.mode == "first_after":
        out["window"] = spec.window
    return out


# ------------------------------------------------------- 配置指纹与呈现 ---

def perf_config_sha(config: dict) -> str:
    """perf 配置的规范 JSON SHA256（runner 并入 sink 指纹、perf.json 记 config_sha）。"""
    blob = json.dumps(config, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def summary_view(metrics: dict) -> dict:
    """完整指标结果 → summary.json 的 perf 摘要键（每指标 median/min/max）。"""
    return {
        name: {"unit": m["unit"], "n": m["stats"]["n"],
               "median": m["stats"]["median"], "min": m["stats"]["min"],
               "max": m["stats"]["max"]}
        for name, m in metrics.items()
    }


def _fmt(v) -> str:
    return "—" if v is None else f"{v:.6g}"


def metrics_markdown(metrics: dict) -> str:
    """指标结果 → perf.md 的人读表（只出统计行；instances 明细在 perf.json）。"""
    rows = ["| 指标 | 模式 | 单位 | n | unmatched | min | median | p95 | max |",
            "|---|---|---|---|---|---|---|---|---|"]
    for name in sorted(metrics):
        m = metrics[name]
        st = m["stats"]
        rows.append(
            f"| `{name}` | {m['mode']} | {m['unit']} | {st['n']} | {st['unmatched']} "
            f"| {_fmt(st['min'])} | {_fmt(st['median'])} | {_fmt(st['p95'])} | {_fmt(st['max'])} |")
    return "\n".join(rows) + (
        "\n\n（时间值按各指标的 unit 列显示；unmatched 仅 first_after 有意义"
        "——窗口内没找到 to 事件的 from 计数；逐次明细见 perf.json 的 instances。）")


def perf_document(title: str, metrics: dict) -> str:
    return f"# {title}\n\n{metrics_markdown(metrics)}\n"
