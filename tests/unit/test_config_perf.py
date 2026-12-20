"""[runs.X.perf] 配置解析单测（ADR-028 §2）：strict keys、声明期校验、缺省不产出。"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from decodehub.app.config import load_config
from decodehub.shared.errors import ConfigError


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "decodehub.toml"
    p.write_text(body, encoding="utf-8")
    return p


def _load(tmp_path: Path, body: str):
    return load_config(_write(tmp_path, body))


_TOML_HEAD = """
version = 1
[runs.main]
[runs.main.decode.sources.la]
format = "kingst_csv"
[runs.main.decode.locks.la]
protocol = "spi"
[runs.main.captures]
la = "captures/x.csv"
"""


def _perf_body(perf_toml: str) -> str:
    return _TOML_HEAD + perf_toml


class TestPerfStepParsing:
    def test_valid_full_section(self, tmp_path):
        cfg = _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.cs_to_first_clk]
from = "spi.transfer"
to = "spi.word"
mode = "first_after"
window = "inside"
unit = "us"
[runs.main.perf.metrics.duration_transfer]
from = "spi.transfer"
mode = "duration"
unit = "ms"
[runs.main.perf.thresholds.cs_to_first_clk]
regress_us = 2.0
"""))
        perf = cfg.runs["main"].perf
        assert set(perf.metrics) == {"cs_to_first_clk", "duration_transfer"}
        assert perf.metrics["cs_to_first_clk"].to_kind == "spi.word"
        assert perf.metrics["duration_transfer"].to_kind is None
        assert perf.thresholds == {"cs_to_first_clk": {"regress_us": 2.0}}

    def test_no_perf_section_means_none(self, tmp_path):
        cfg = _load(tmp_path, _TOML_HEAD)
        assert cfg.runs["main"].perf is None

    def test_unknown_perf_key(self, tmp_path):
        with pytest.raises(ConfigError, match="未知字段 'metric'"):
            _load(tmp_path, _perf_body("""
[runs.main.perf]
metric = 1
"""))

    def test_unknown_metric_field(self, tmp_path):
        with pytest.raises(ConfigError, match="未知字段 'group_by'"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
to = "b"
mode = "first_after"
group_by = "source"
"""))

    def test_invalid_mode(self, tmp_path):
        with pytest.raises(ConfigError, match="mode 必须是"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
to = "b"
mode = "between"
"""))

    def test_invalid_unit(self, tmp_path):
        with pytest.raises(ConfigError, match="unit 必须是"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
mode = "duration"
unit = "ns"
"""))

    def test_threshold_without_metric(self, tmp_path):
        with pytest.raises(ConfigError, match="未在本 run 的 perf.metrics 里声明"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
mode = "duration"
[runs.main.perf.thresholds.typo_name]
regress_us = 1.0
"""))

    def test_threshold_unknown_key_and_bad_value(self, tmp_path):
        with pytest.raises(ConfigError, match="未知字段 'regress_ms'"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
mode = "duration"
[runs.main.perf.thresholds.m]
regress_ms = 1.0
"""))
        with pytest.raises(ConfigError, match="regress_us 必须 > 0"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
mode = "duration"
[runs.main.perf.thresholds.m]
regress_us = 0
"""))

    def test_threshold_missing_value(self, tmp_path):
        with pytest.raises(ConfigError, match="缺少必填字段 regress_us"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
mode = "duration"
[runs.main.perf.thresholds.m]
"""))

    def test_empty_metrics_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="缺少必填段"):
            _load(tmp_path, _perf_body("""
[runs.main.perf]
thresholds = {}
"""))
        # metrics 表存在但为空 → 同样拒绝
        with pytest.raises(ConfigError, match="metrics 不能为空"):
            _load(tmp_path, _perf_body("""
[runs.main.perf.metrics]
"""))

    def test_validate_command_reports_perf_errors(self, tmp_path):
        # 声明期错误对 decodehub validate 立即可见（CI 首道防线）
        _write(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
to = "a"
mode = "first_after"
"""))
        from decodehub.cli.main import main
        assert main(["validate", str(tmp_path / "decodehub.toml")]) == 1

    def test_toml_inline_form_equivalent(self, tmp_path):
        # 行内表写法与子表写法解析结果一致
        cfg = _load(tmp_path, _perf_body("""
[runs.main.perf.metrics.m]
from = "a"
to = "b"
mode = "first_after"
unit = "ms"
[runs.main.perf.thresholds.m]
regress_us = 3.5
"""))
        assert cfg.runs["main"].perf.metrics["m"].unit == "ms"
        assert cfg.runs["main"].perf.thresholds["m"]["regress_us"] == 3.5


def _raw(toml_text: str) -> dict:
    return tomllib.loads(toml_text)
