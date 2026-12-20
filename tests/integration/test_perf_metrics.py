"""性能度量端到端集成（ADR-028 §5/§7）：examples/perf-demo 双采集 run →
perf.json/perf.md → diff --perf（Δ≈−9.5µs、REGRESSION 判定、退出码）；增量运行
改 perf 配置重算、不改则沿用（sink 指纹）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from decodehub.cli.main import main

ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE = ROOT / "examples" / "perf-demo"


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    """跑一遍 examples/perf-demo：make_captures.py + 两 run，返回项目目录。"""
    project = tmp_path_factory.mktemp("perf-demo")
    r = subprocess.run([sys.executable, str(EXAMPLE / "make_captures.py"), str(project)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    toml = project / "decodehub.toml"
    toml.write_text((EXAMPLE / "decodehub.toml").read_text(encoding="utf-8"),
                    encoding="utf-8")
    assert main(["run", str(toml), "--run", "slow"]) == 0
    assert main(["run", str(toml), "--run", "fast"]) == 0
    return project


def _perf(project: Path, run: str, label: str) -> dict:
    return json.loads((project / "reports" / run / label / "perf.json")
                      .read_text(encoding="utf-8"))


class TestDemoEndToEnd:
    def test_runs_produce_perf_artifacts(self, demo):
        for run, label in (("slow", "spi_slow"), ("fast", "spi_fast")):
            d = demo / "reports" / run / label
            doc = _perf(demo, run, label)
            assert doc["schema_version"] == "1.0"
            assert doc["run"] == run and doc["label"] == label
            assert doc["config_sha"]  # 指纹可审计
            assert set(doc["metrics"]) == {"cs_to_first_clk", "gap_transfer",
                                           "duration_transfer"}
            m = doc["metrics"]["cs_to_first_clk"]
            assert m["mode"] == "first_after" and m["unit"] == "us"
            assert m["stats"]["n"] == 3 and m["stats"]["unmatched"] == 0
            assert (d / "perf.md").is_file()
            md = (d / "perf.md").read_text(encoding="utf-8")
            assert "`cs_to_first_clk` | first_after | us | 3" in md
            index = (demo / "reports" / run / "index.md").read_text(encoding="utf-8")
            assert "perf.json" in index  # index 提及 perf 制品
            summary = json.loads((demo / "reports" / run / "summary.json")
                                 .read_text(encoding="utf-8"))
            perf_key = summary["outcomes"][0]["perf"]
            assert perf_key["cs_to_first_clk"]["n"] == 3
            assert set(perf_key["cs_to_first_clk"]) == {"unit", "n", "median", "min", "max"}

    def test_demo_medians(self, demo):
        slow = _perf(demo, "slow", "spi_slow")["metrics"]["cs_to_first_clk"]["stats"]
        fast = _perf(demo, "fast", "spi_fast")["metrics"]["cs_to_first_clk"]["stats"]
        assert slow["median"] == pytest.approx(10.0, abs=0.05)   # ≈10µs
        assert fast["median"] < 1.0                              # < 1µs
        assert fast["median"] == pytest.approx(0.5, abs=0.05)
        # duration/gap 也照实产出（transfer 因 lead 变短；gap 与 lead 无关不变）
        assert _perf(demo, "slow", "spi_slow")["metrics"]["gap_transfer"]["stats"]["n"] == 2

    def test_diff_perf_improvement_direction(self, demo, capsys):
        """slow→fast：Δ=−9.5µs（优化）——差异如实呈现、退出码 1、不判 REGRESSION。"""
        a = str(demo / "reports" / "slow" / "spi_slow" / "perf.json")
        b = str(demo / "reports" / "fast" / "spi_fast" / "perf.json")
        cfg = str(demo / "decodehub.toml")
        assert main(["diff", "--perf", a, b, "--config", cfg]) == 1
        out = capsys.readouterr().out
        assert "-9.5" in out and "❌ 存在指标差异" in out
        assert "**REGRESSION**" not in out  # 优化方向（median 下降）不是回退
        assert "性能回归（REGRESSION）:" not in out

    def test_diff_perf_regression_direction(self, demo, capsys):
        """fast→slow（A/B 对调）：Δ=+9.5µs，回退超阈值 → REGRESSION、退出码 1。"""
        a = str(demo / "reports" / "fast" / "spi_fast" / "perf.json")
        b = str(demo / "reports" / "slow" / "spi_slow" / "perf.json")
        cfg = str(demo / "decodehub.toml")
        assert main(["diff", "--perf", a, b, "--config", cfg]) == 1
        out = capsys.readouterr().out
        assert "**REGRESSION**" in out and "+9.5" in out
        assert "性能回归（REGRESSION）: cs_to_first_clk" in out
        assert "cs_to_first_clk regress_us=2" in out  # 阈值来源透明

    def test_diff_perf_identical_exit_zero(self, demo, capsys):
        p = str(demo / "reports" / "slow" / "spi_slow" / "perf.json")
        assert main(["diff", "--perf", p, p]) == 0
        out = capsys.readouterr().out
        assert "指标一致" in out
        # 对自身对比无 --config（cwd 无 decodehub.toml）→ 只呈现不判定，不报错

    def test_diff_perf_without_thresholds_still_exit_one(self, demo, tmp_path, capsys):
        """配置存在但无该指标阈值 → 只呈现不判定；差异仍退出码 1。"""
        bare = tmp_path / "bare.toml"
        bare.write_text("version = 1\n[runs.x]\n[runs.x.decode.sources.la]"
                        "\nformat = \"kingst_csv\"\n[runs.x.decode.locks.la]"
                        "\nprotocol = \"spi\"\n[runs.x.captures]\nla = \"c.csv\"\n",
                        encoding="utf-8")
        a = str(demo / "reports" / "fast" / "spi_fast" / "perf.json")
        b = str(demo / "reports" / "slow" / "spi_slow" / "perf.json")
        assert main(["diff", "--perf", a, b, "--config", str(bare)]) == 1
        out = capsys.readouterr().out
        assert "**REGRESSION**" not in out and "存在指标差异" in out

    def test_diff_perf_malformed_input_fails_fast(self, tmp_path, capsys):
        bad = tmp_path / "bad.json"
        bad.write_text('{"metrics": "not-a-table"}', encoding="utf-8")
        other = tmp_path / "other.json"
        other.write_text('{"metrics": {}}', encoding="utf-8")
        assert main(["diff", "--perf", str(bad), str(other)]) == 1
        assert "缺少 metrics 表" in capsys.readouterr().err


# ------------------------------------------------------- 增量与指纹（ADR-025）---

@pytest.fixture()
def uart_project(tmp_path):
    from decodehub.decode.synth import encode_uart, save_kingst_csv

    csv = tmp_path / "captures" / "la.csv"
    csv.parent.mkdir()
    save_kingst_csv(encode_uart(b"PERF", baud=115200, idle_bits=2.0, seed=1), csv)
    (tmp_path / "decodehub.toml").write_text("""
version = 1
[runs.main]
[runs.main.decode.sources.la]
format = "kingst_csv"
[[runs.main.decode.locks]]
source = "la"
protocol = "uart"
params = { baud = 115200 }
[runs.main.captures]
la = "captures/la.csv"
[runs.main.perf.metrics.frame_duration]
from = "uart.frame"
mode = "duration"
unit = "us"
""", encoding="utf-8")
    return tmp_path


def _age(path: Path) -> None:
    os.utime(path, (1000000000, 1000000000))


class TestIncremental:
    def test_unchanged_config_reuses_perf_json(self, uart_project):
        toml = str(uart_project / "decodehub.toml")
        perf = uart_project / "reports" / "main" / "la" / "perf.json"
        assert main(["run", toml]) == 0
        assert perf.is_file()
        _age(perf)
        assert main(["run", toml, "--incremental"]) == 0
        assert perf.stat().st_mtime == 1000000000  # 沿用旧 perf.json
        manifest = json.loads((uart_project / "reports" / "main" / "la" / "manifest.json")
                              .read_text(encoding="utf-8"))
        assert {v["status"] for v in manifest["sinks"].values()} == {"skipped"}

    def test_changed_perf_config_triggers_full_rerun(self, uart_project):
        toml_path = uart_project / "decodehub.toml"
        perf = uart_project / "reports" / "main" / "la" / "perf.json"
        assert main(["run", str(toml_path)]) == 0
        _age(perf)

        toml_path.write_text(toml_path.read_text(encoding="utf-8") + """
[runs.main.perf.metrics.frame_gap]
from = "uart.frame"
mode = "gap"
unit = "us"
""", encoding="utf-8")
        assert main(["run", str(toml_path), "--incremental"]) == 0

        assert perf.stat().st_mtime > 1000000000  # 重算并重写
        doc = json.loads(perf.read_text(encoding="utf-8"))
        assert set(doc["metrics"]) == {"frame_duration", "frame_gap"}
        manifest = json.loads((uart_project / "reports" / "main" / "la" / "manifest.json")
                              .read_text(encoding="utf-8"))
        assert {v["status"] for v in manifest["sinks"].values()} == {"rerun"}

    def test_changed_threshold_reruns_too(self, uart_project):
        """阈值也算 perf 配置：改 regress_us → 指纹失效重算，config_sha 随配置变。"""
        toml_path = uart_project / "decodehub.toml"
        perf = uart_project / "reports" / "main" / "la" / "perf.json"
        assert main(["run", str(toml_path)]) == 0
        _age(perf)
        old_sha = json.loads(perf.read_text(encoding="utf-8"))["config_sha"]

        toml_path.write_text(toml_path.read_text(encoding="utf-8") + """
[runs.main.perf.thresholds.frame_duration]
regress_us = 1.0
""", encoding="utf-8")
        assert main(["run", str(toml_path), "--incremental"]) == 0
        assert perf.stat().st_mtime > 1000000000
        doc = json.loads(perf.read_text(encoding="utf-8"))
        assert doc["config_sha"] != old_sha  # config_sha 随配置变（diff 由此提示不一致）

        manifest = json.loads((uart_project / "reports" / "main" / "la" / "manifest.json")
                              .read_text(encoding="utf-8"))
        assert {v["status"] for v in manifest["sinks"].values()} == {"rerun"}

    def test_perf_summary_survives_skip(self, uart_project, capsys):
        """全部 sink 跳过时，summary 的 perf 摘要来自旧 perf.json（不空缺）。"""
        toml = str(uart_project / "decodehub.toml")
        assert main(["run", toml]) == 0
        summary = uart_project / "reports" / "main" / "summary.json"
        assert main(["run", toml, "--incremental"]) == 0
        s2 = json.loads(summary.read_text(encoding="utf-8"))
        assert s2["outcomes"][0]["perf"]["frame_duration"]["n"] > 0
        assert s2["outcomes"][0]["skipped_sinks"] == 1
