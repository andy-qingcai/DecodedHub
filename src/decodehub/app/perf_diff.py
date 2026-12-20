"""性能指标对比（ADR-028）：两份 perf.json 的回归对比（`decodehub diff --perf`）。

与 decoded.json 的事件流对比（app/diffing.py，ADR-015）互补：那边比"事件内容
序列"（忽略时间戳），这里比"事件时间统计"——固件改代码后重新采集，量化
性能差距（如 SPI CS 拉低→首时钟沿延迟 10µs → 0.5µs）。

对比语义：逐指标呈现 old/new 的 median（附 min/max、n、unmatched）与
Δ（新−旧，带符号，按指标自身的 unit 显示，内部一律换算成秒比较）。
配置声明了阈值的指标（``[runs.X.perf.thresholds.<指标>] regress_us``），
新 median 比旧 median **回退**（增大）超过阈值 → 该行标 ``REGRESSION``。
退出码与既有 diff 一致：全部一致 0；有差异（含 REGRESSION、仅单侧有的指标）
1。perf.json 结构不合法 → ConfigError（fail fast，不做容错对比）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..decode.perf import PERF_SCHEMA_VERSION
from ..shared.errors import ConfigError

# 1 个输出单位 = 多少秒（与 decode/perf 的单位表同构；此处独立成对换算）
_UNIT_IN_SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1.0}


def load_perf(path: str | Path) -> dict:
    """读入并校验一份 perf.json（结构不合法即 ConfigError）。"""
    p = Path(path)
    if not p.is_file():
        raise ConfigError(
            f"perf.json 不存在: {p}（先在 decodehub.toml 的 [runs.X.perf] 声明指标"
            f"并 decodehub run；diff --perf 以它为输入）")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ConfigError(f"不是合法 JSON: {p}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("metrics"), dict):
        raise ConfigError(f"缺少 metrics 表（不是 decodehub 的 perf.json）: {p}")
    if data.get("schema_version") != PERF_SCHEMA_VERSION:
        raise ConfigError(
            f"perf schema_version={data.get('schema_version')!r} 不兼容"
            f"（当前 {PERF_SCHEMA_VERSION!r}）: {p}")
    for name, m in data["metrics"].items():
        if not isinstance(m, dict) or not isinstance(m.get("stats"), dict):
            raise ConfigError(f"perf.json 指标 {name!r} 结构不合法（缺 stats 表）: {p}")
        if not isinstance(m.get("unit"), str) or m["unit"] not in _UNIT_IN_SECONDS:
            raise ConfigError(f"perf.json 指标 {name!r} 结构不合法（unit 非法）: {p}")
    return data


def resolve_thresholds(config_path: str | Path | None, run_a: str, run_b: str,
                       ) -> dict[str, dict]:
    """回归阈值来源 = 配置文件：新 (B) run 的 thresholds 优先，缺的指标回退旧 (A) run。

    无配置文件（或两侧 run 都不在配置里）→ {}：只呈现不判定（ADR-028）。
    显式指定的配置路径不存在/不合法 → ConfigError 照常抛出（fail fast）。
    """
    from .config import find_config, load_config  # 局部导入避免 app 内环

    try:
        p = find_config(config_path)
    except ConfigError:
        return {}
    config = load_config(p)

    def _of(run_name: str) -> dict:
        run = config.runs.get(run_name)
        return dict(run.perf.thresholds) if run is not None and run.perf else {}

    return {**_of(run_a), **_of(run_b)}


def _to_s(v: float | None, unit: str) -> float | None:
    return None if v is None else v * _UNIT_IN_SECONDS[unit]


@dataclass
class PerfDiffReport:
    identical: bool
    a_path: str
    b_path: str
    regressions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    threshold_lines: list[str] = field(default_factory=list)

    def markdown(self) -> str:
        head = (f"## 性能指标对比（median 回退超阈值 → REGRESSION）\n"
                f"- 旧 (A): `{self.a_path}`\n- 新 (B): `{self.b_path}`\n\n")
        if self.identical:
            return head + "✅ **指标一致**（两侧指标名与统计逐项相同）\n"
        table = ["| 指标 | 单位 | n 旧→新 | unmatched 旧→新 | median 旧 | median 新 "
                 "| Δ(新−旧) | min 旧→新 | max 旧→新 | 判定 |",
                 "|---|---|---|---|---|---|---|---|---|---|"]
        table += ["| " + " | ".join(r) + " |" for r in self.rows]
        lines = table
        if self.threshold_lines:
            lines.append("")
            lines.append("阈值（来自配置 [runs.*.perf.thresholds]，"
                         "median 回退 = 新−旧 > 阈值）: " + "; ".join(self.threshold_lines))
        if self.notes:
            lines.append("")
            lines += self.notes
        return head + "\n".join(lines) + "\n"


def _fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:.6g}"


def _sgn(v: float | None) -> str:
    return "—" if v is None else ("0" if v == 0 else f"{v:+.6g}")


def diff_perf(a: dict, b: dict, a_path: str = "A", b_path: str = "B",
              thresholds: dict[str, dict] | None = None) -> PerfDiffReport:
    """两份 perf.json 文档 → 对比报告。thresholds = {指标: {"regress_us": v}}。"""
    thresholds = thresholds or {}
    rep = PerfDiffReport(identical=True, a_path=a_path, b_path=b_path)
    ma, mb = a.get("metrics", {}), b.get("metrics", {})

    sha_a, sha_b = a.get("config_sha"), b.get("config_sha")
    if sha_a and sha_b and sha_a != sha_b:
        rep.notes.append("⚠ 两次运行的 perf 配置不同（config_sha 不一致）——"
                         "指标定义可能已变，数值对比请先核对指标声明。")

    for name in sorted(set(ma) | set(mb)):
        if name not in mb or name not in ma:
            rep.identical = False
            side = "仅旧 (A) 有" if name in ma else "仅新 (B) 有"
            rep.rows.append([f"`{name}`", "—", "—", "—", "—", "—", "—", "—", "—", side])
            continue
        old, new = ma[name], mb[name]
        so, sn = old["stats"], new["stats"]
        unit = new["unit"]  # 显示单位随新侧（两侧配置一致时即旧侧单位）
        med_o_s = _to_s(so.get("median"), old["unit"])
        med_n_s = _to_s(sn.get("median"), new["unit"])
        delta_s = None if (med_o_s is None or med_n_s is None) else med_n_s - med_o_s
        delta_show = _sgn(None if delta_s is None
                          else delta_s / _UNIT_IN_SECONDS[unit])

        verdict = "—"
        thr = thresholds.get(name)
        if thr and med_o_s is not None and med_n_s is not None:
            limit_s = thr["regress_us"] * 1e-6  # regress_us 键名自带微秒单位
            if delta_s > limit_s:
                verdict = "**REGRESSION**"
                rep.regressions.append(name)
        if so != sn or old.get("unit") != new.get("unit"):
            rep.identical = False

        rep.rows.append([
            f"`{name}`", unit,
            f"{so.get('n')}→{sn.get('n')}",
            f"{so.get('unmatched')}→{sn.get('unmatched')}",
            _fmt(so.get("median")), _fmt(sn.get("median")), delta_show,
            f"{_fmt(so.get('min'))}→{_fmt(sn.get('min'))}",
            f"{_fmt(so.get('max'))}→{_fmt(sn.get('max'))}",
            verdict,
        ])
        if thr:
            rep.threshold_lines.append(f"{name} regress_us={thr['regress_us']:g}")

    if rep.regressions:
        rep.identical = False
    return rep


def perf_diff_files(path_a: str | Path, path_b: str | Path,
                    config_path: str | Path | None = None,
                    thresholds: dict[str, dict] | None = None) -> PerfDiffReport:
    a = load_perf(path_a)
    b = load_perf(path_b)
    if thresholds is None:
        thresholds = resolve_thresholds(config_path, str(a.get("run", "")),
                                        str(b.get("run", "")))
    return diff_perf(a, b, a_path=str(path_a), b_path=str(path_b), thresholds=thresholds)
