# SPI 固件性能回归演示（ADR-028）

同一组 SPI 事务合成两版采集：`spi_slow`（CS 拉低后空转 ~10µs 才出首时钟，
模拟启动时的软件耗时）与 `spi_fast`（优化后 ~0.5µs）。`[runs.*.perf]` 声明三个
指标（CS→首 CLK 的 `first_after`、transfer 间 `gap`、transfer `duration`），
`decodehub diff --perf` 量化两次运行的差距并按 `regress_us` 阈值判 REGRESSION。

```bash
python make_captures.py
decodehub validate
decodehub run --run slow && decodehub run --run fast
decodehub diff --perf reports/slow/spi_slow/perf.json reports/fast/spi_fast/perf.json
```

期望输出：`cs_to_first_clk` 的 median 从 ≈10µs 降到 ≈0.5µs（Δ≈−9.5µs，优化方向
不判 REGRESSION）；把 A/B 对调（`reports/fast/... reports/slow/...`）即
Δ≈+9.5µs 且判定 **REGRESSION**（median 回退 > `regress_us`=2µs）——两种顺序
退出码都是 1（差异即 1，与 decoded.json 的 diff 同语义）。指标语义见
`docs/adr/ADR-028-performance-metrics.md`。
