"""性能度量核心单测（ADR-028）：三种 mode 的精确定义、窗口边界、unmatched、
p95 nearest-rank 锚点、单位换算、声明校验拒绝项。

语义以 docs/adr/ADR-028-performance-metrics.md 为准；本文只锁行为。
"""

from __future__ import annotations

import pytest

from decodehub.decode.events import DecodedEvent
from decodehub.decode.perf import (compute_metric, event_from_dict,
                                   metrics_markdown, parse_metric_spec,
                                   perf_config_sha, summary_view)
from decodehub.shared.errors import ConfigError


def ev(kind: str, t0: float, t1: float, label: str = "") -> DecodedEvent:
    return DecodedEvent(kind, t0, t1, label)


def spec(**kw):
    kw.setdefault("mode", "first_after")
    return parse_metric_spec(kw.pop("name", "m"), kw)


# ------------------------------------------------------- 声明校验（拒绝项）---

class TestParseMetricSpec:
    def test_first_after_requires_to(self):
        with pytest.raises(ConfigError, match="必须给 to"):
            parse_metric_spec("m", {"from": "spi.transfer", "mode": "first_after"})

    def test_from_equals_to_rejected(self):
        with pytest.raises(ConfigError, match="不得为同一 kind"):
            parse_metric_spec("m", {"from": "spi.transfer", "to": "spi.transfer",
                                    "mode": "first_after"})

    def test_duration_gap_must_omit_to(self):
        for mode in ("duration", "gap"):
            with pytest.raises(ConfigError, match="必须省略 to"):
                parse_metric_spec("m", {"from": "a", "to": "b", "mode": mode})

    def test_window_is_first_after_only(self):
        with pytest.raises(ConfigError, match="first_after 专用"):
            parse_metric_spec("m", {"from": "a", "mode": "duration", "window": "open"})
        with pytest.raises(ConfigError, match="window 必须是"):
            parse_metric_spec("m", {"from": "a", "to": "b", "mode": "first_after",
                                    "window": "everywhere"})

    def test_mode_unit_vocabulary(self):
        with pytest.raises(ConfigError, match="mode 必须是"):
            parse_metric_spec("m", {"from": "a", "to": "b", "mode": "between"})
        with pytest.raises(ConfigError, match="unit 必须是"):
            parse_metric_spec("m", {"from": "a", "mode": "duration", "unit": "ns"})

    def test_wildcard_rejected(self):
        with pytest.raises(ConfigError, match="通配"):
            parse_metric_spec("m", {"from": "spi.*", "to": "spi.word",
                                    "mode": "first_after"})
        with pytest.raises(ConfigError, match="通配"):
            parse_metric_spec("m", {"from": "a", "to": "b.*", "mode": "first_after"})

    def test_strict_keys(self):
        with pytest.raises(ConfigError, match="未知字段"):
            parse_metric_spec("m", {"from": "a", "to": "b", "mode": "first_after",
                                    "group_by": "source"})

    def test_missing_from(self):
        with pytest.raises(ConfigError, match="缺少必填字段 from"):
            parse_metric_spec("m", {"to": "b", "mode": "first_after"})

    def test_defaults_and_canonical_dict(self):
        s = parse_metric_spec("m", {"from": "a", "to": "b", "mode": "first_after"})
        assert s.window == "inside" and s.unit == "us"
        assert s.to_dict() == {"from": "a", "to": "b", "mode": "first_after",
                               "unit": "us", "window": "inside"}
        d = parse_metric_spec("g", {"from": "a", "mode": "gap", "unit": "ms"})
        assert d.to_dict() == {"from": "a", "mode": "gap", "unit": "ms"}  # 无 window/to


# ------------------------------------------------------------ first_after ---

class TestFirstAfter:
    def test_value_is_to_start_minus_from_start(self):
        events = [ev("t", 10e-6, 20e-6, "T"),
                  ev("w", 12.5e-6, 13e-6, "W")]
        m = compute_metric(events, spec(name="d", **{"from": "t", "to": "w"}))
        assert m["stats"]["n"] == 1
        assert m["stats"]["median"] == pytest.approx(2.5)  # us
        assert m["instances"][0] == {"t": 10e-6, "value": 2.5,
                                     "from_label": "T", "to_label": "W"}

    def test_inside_window_closed_boundaries(self):
        # to 恰落在 from.t_end（闭区间上界）→ 命中；再晚一点 → unmatched
        events = [ev("t", 0.0, 10e-6, "T"), ev("w", 10e-6, 11e-6)]
        m = compute_metric(events, spec(**{"from": "t", "to": "w"}))
        assert m["stats"]["unmatched"] == 0
        assert m["stats"]["n"] == 1
        late = [ev("t", 0.0, 10e-6, "T"), ev("w", 10.001e-6, 11e-6)]
        m2 = compute_metric(late, spec(**{"from": "t", "to": "w"}))
        assert m2["stats"]["n"] == 0 and m2["stats"]["unmatched"] == 1

    def test_inside_takes_first_to_at_or_after_from_start(self):
        # from.t_start 之前的 to 不算；之后的第一个算
        events = [ev("w", -5e-6, -4e-6, "early"), ev("t", 0.0, 10e-6),
                  ev("w", 1e-6, 2e-6, "first"), ev("w", 2e-6, 3e-6, "second")]
        m = compute_metric(events, spec(**{"from": "t", "to": "w"}))
        assert m["stats"]["n"] == 1
        assert m["instances"][0]["to_label"] == "first"
        assert m["stats"]["median"] == pytest.approx(1.0)

    def test_open_window_extends_to_next_from(self):
        # open：上界 = 下一个 from.t_start（半开）。to 在下一 from 之前 → 归当前
        events = [ev("t", 0.0, 5e-6), ev("t", 20e-6, 25e-6),
                  ev("w", 8e-6, 9e-6)]  # 8µs 在 (0, 20) → 归第一个 from
        m = compute_metric(events, spec(name="d", window="open",
                                        **{"from": "t", "to": "w"}))
        assert m["stats"]["n"] == 1
        assert m["instances"][0]["t"] == 0.0
        assert m["instances"][0]["value"] == pytest.approx(8.0)

    def test_open_window_boundary_exclusive(self):
        # to 恰在下一个 from.t_start → 不归当前（半开区间），归下一个 from
        events = [ev("t", 0.0, 5e-6), ev("t", 20e-6, 25e-6),
                  ev("w", 20e-6, 21e-6)]
        m = compute_metric(events, spec(name="d", window="open",
                                        **{"from": "t", "to": "w"}))
        assert m["stats"]["n"] == 1 and m["stats"]["unmatched"] == 1
        assert m["instances"][0]["t"] == 20e-6
        assert m["instances"][0]["value"] == pytest.approx(0.0)

    def test_open_window_last_from_unbounded(self):
        events = [ev("t", 0.0, 5e-6), ev("t", 20e-6, 25e-6),
                  ev("w", 100e-6, 101e-6)]  # 只落在最后一个 from 的开窗口
        m = compute_metric(events, spec(name="d", window="open",
                                        **{"from": "t", "to": "w"}))
        assert m["stats"]["n"] == 1 and m["stats"]["unmatched"] == 1
        assert m["instances"][0]["t"] == 20e-6

    def test_unmatched_counted_not_fabricated(self):
        events = [ev("t", 0.0, 5e-6), ev("t", 10e-6, 15e-6)]  # 无任何 to
        m = compute_metric(events, spec(**{"from": "t", "to": "w"}))
        assert m["stats"] == {"n": 0, "unmatched": 2, "min": None, "max": None,
                              "mean": None, "median": None, "p95": None}

    def test_matching_does_not_consume(self):
        # from 事件时间上可重叠：同一个 to 事件被两个 from 各自命中（不消耗），
        # 同一指标重复计算结果也不变
        events = [ev("t", 0.0, 10e-6), ev("t", 2e-6, 12e-6), ev("w", 5e-6, 6e-6)]
        s = spec(**{"from": "t", "to": "w"})
        m = compute_metric(events, s)
        assert m["stats"]["n"] == 2
        assert [i["value"] for i in m["instances"]] == [5.0, 3.0]
        assert compute_metric(events, s)["stats"]["n"] == 2  # 事件列表不被消耗

    def test_window_key_present_only_for_first_after(self):
        m = compute_metric([], spec(**{"from": "t", "to": "w"}))
        assert m["window"] == "inside"
        d = compute_metric([], parse_metric_spec("g", {"from": "t", "mode": "gap"}))
        assert "window" not in d


# ---------------------------------------------------------------- duration ---

class TestDuration:
    def test_per_event_end_minus_start(self):
        events = [ev("t", 0.0, 2.5e-6), ev("t", 10e-6, 13e-6)]
        m = compute_metric(events, parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert m["stats"]["n"] == 2
        assert [i["value"] for i in m["instances"]] == [2.5, 3.0]
        assert m["stats"]["median"] == pytest.approx(2.75)

    def test_ignores_other_kinds(self):
        events = [ev("t", 0.0, 2e-6), ev("w", 0.0, 9e-6)]
        m = compute_metric(events, parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert m["stats"]["n"] == 1 and m["stats"]["median"] == pytest.approx(2.0)


# --------------------------------------------------------------------- gap ---

class TestGap:
    def test_adjacent_sorted_pairs_next_start_minus_prev_end(self):
        events = [ev("t", 30e-6, 40e-6), ev("t", 0.0, 10e-6), ev("t", 52e-6, 60e-6)]
        m = compute_metric(events, parse_metric_spec("g", {"from": "t", "mode": "gap"}))
        assert m["stats"]["n"] == 2
        assert [i["value"] for i in m["instances"]] == [20.0, 12.0]  # 排序后相邻

    def test_single_event_empty(self):
        m = compute_metric([ev("t", 0.0, 1e-6)],
                           parse_metric_spec("g", {"from": "t", "mode": "gap"}))
        assert m["stats"]["n"] == 0 and m["instances"] == []
        assert m["stats"]["median"] is None

    def test_overlapping_events_positive_gap_only_by_definition(self):
        # t[i+1].t_start < t[i].t_end → 负值照实输出（语义是定义，不是纠错）
        events = [ev("t", 0.0, 10e-6), ev("t", 5e-6, 8e-6)]
        m = compute_metric(events, parse_metric_spec("g", {"from": "t", "mode": "gap"}))
        assert m["instances"][0]["value"] == pytest.approx(-5.0)


# ------------------------------------------------------------ 统计与换算 ---

class TestStats:
    def test_p95_nearest_rank_anchors(self):
        # 时长 = 1..n 微秒；p95 = 升序第 ceil(0.95n) 个
        for n, want in ((1, 1), (2, 2), (19, 19), (20, 19), (21, 20), (40, 38), (100, 95)):
            events = [ev("t", (i - 1) * 1e-6, (i - 1) * 1e-6 + i * 1e-6)
                      for i in range(1, n + 1)]
            m = compute_metric(events, parse_metric_spec(
                "d", {"from": "t", "mode": "duration", "unit": "us"}))
            assert m["stats"]["p95"] == float(want), (n, m["stats"]["p95"])

    def test_median_even_n_averages_middle_two(self):
        events = [ev("t", 0.0, 1e-6), ev("t", 10e-6, 13e-6)]  # 时长 1µs / 3µs
        m = compute_metric(events, parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert m["stats"]["median"] == pytest.approx(2.0)  # (1+3)/2 µs

    def test_unit_conversion(self):
        events = [ev("t", 0.0, 2.5e-3)]  # 2.5ms
        ms = compute_metric(events, parse_metric_spec(
            "d", {"from": "t", "mode": "duration", "unit": "ms"}))
        s = compute_metric(events, parse_metric_spec(
            "d", {"from": "t", "mode": "duration", "unit": "s"}))
        assert ms["stats"]["median"] == pytest.approx(2.5)
        assert s["stats"]["median"] == pytest.approx(0.0025)

    def test_empty_input(self):
        m = compute_metric([], parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert m["stats"]["n"] == 0 and m["stats"]["min"] is None
        assert m["stats"]["unmatched"] == 0  # 非 first_after 恒 0

    def test_nine_significant_digit_rounding(self):
        events = [ev("t", 0.0, 1e-6 / 3)]  # 0.333…µs
        m = compute_metric(events, parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert m["stats"]["median"] == float(f"{1e-6 / 3 * 1e6:.9g}")


# -------------------------------------------------------------- 辅助函数 ---

class TestCsLeadClocks:
    """encode_spi 的 cs_lead_clocks（ADR-028 §5）：CS 激活 → 首采样沿被拉长 N 个位时钟。"""

    def test_lead_measured_via_first_after(self, tmp_path):
        from decodehub.decode.synth import encode_spi, save_kingst_csv

        def cs_gap_us(lead: int) -> float:
            csv = tmp_path / f"lead{lead}.csv"
            save_kingst_csv(encode_spi([0xA5, 0x5A], freq=2e6, cs_lead_clocks=lead), csv)
            from decodehub.acquisition.service import load_capture
            from decodehub.app import services
            from decodehub.app.session import SessionState

            state = SessionState()
            services.ingest(state, str(csv), "kingst_csv", {})
            services.lock_protocol(state, "spi", {"clk": "CLK", "mosi": "MOSI", "cs": "CS"},
                                   None)
            services.run_decode(state, None, None)
            events = next(iter(state.reports.values())).events
            m = compute_metric(events, spec(name="d", **{"from": "spi.transfer",
                                                         "to": "spi.word"}))
            return m["stats"]["median"]

        base = cs_gap_us(0)                       # 无 lead：恰 1 个位时钟 = 0.5µs
        assert base == pytest.approx(0.5, abs=0.05)
        assert cs_gap_us(19) == pytest.approx(base + 19 * 0.5, abs=0.05)  # +lead 时长

    def test_lead_zero_keeps_waveform_unchanged(self):
        import numpy as np

        from decodehub.decode.synth import encode_spi

        words = [0x12, 0x34, 0x56]
        a = encode_spi(words, freq=1e6, cs_words=[2, 1])
        b = encode_spi(words, freq=1e6, cs_words=[2, 1], cs_lead_clocks=0)
        assert a.t_end == b.t_end and a.edges_t.shape == b.edges_t.shape
        assert np.array_equal(a.edges_t, b.edges_t) and np.array_equal(a.edges_levels, b.edges_levels)

    def test_negative_and_non_int_rejected(self):
        from decodehub.decode.synth import encode_spi

        with pytest.raises(ValueError, match="cs_lead_clocks 必须 ≥ 0"):
            encode_spi([0x01], cs_lead_clocks=-1)
        with pytest.raises(ValueError, match="cs_lead_clocks 必须是整数"):
            encode_spi([0x01], cs_lead_clocks=1.5)


class TestHelpers:
    def test_event_from_dict_base_fields(self):
        # decoded.json 的事件 dict（手写，避免 kind 注册依赖——perf 不依赖呈现注册）
        d = {"kind": "k", "t_start": 1.0, "t_end": 2.0, "label": "L",
             "errors": ["x"], "ann_class": "warn"}
        e = event_from_dict(d)
        assert (e.kind, e.t_start, e.t_end, e.label, e.errors, e.ann_class) == \
            ("k", 1.0, 2.0, "L", ["x"], "warn")

    def test_event_from_dict_tolerates_missing(self):
        e = event_from_dict({"kind": "k"})
        assert e.t_start == 0.0 and e.errors == [] and e.ann_class == "data"

    def test_summary_view_and_sha(self):
        m = compute_metric([ev("t", 0.0, 2e-6)],
                           parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        sv = summary_view({"d": m})
        assert sv == {"d": {"unit": "us", "n": 1, "median": 2.0, "min": 2.0, "max": 2.0}}
        assert perf_config_sha({"a": 1}) == perf_config_sha({"a": 1})
        assert perf_config_sha({"a": 1}) != perf_config_sha({"a": 2})

    def test_markdown_table_shape(self):
        m = compute_metric([ev("t", 0.0, 2e-6)],
                           parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        text = metrics_markdown({"d": m})
        assert "| `d` | duration | us | 1 | 0 | 2 | 2 | 2 | 2 |" in text
        assert "nearest-rank" not in text and "instances" in text  # 明细指向 perf.json

    def test_sorted_instances_regardless_of_input_order(self):
        events = [ev("t", 10e-6, 12e-6), ev("t", 0.0, 2e-6)]
        m = compute_metric(events, parse_metric_spec("d", {"from": "t", "mode": "duration"}))
        assert [i["t"] for i in m["instances"]] == [0.0, 10e-6]
