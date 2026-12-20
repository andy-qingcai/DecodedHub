# 性能度量层（perf metrics）实施计划（2026-12-20）

> **执行方式：** 统筹者派发单个开发 agent（子系统跨 5 个挂载点，单 agent 保证一致性），
> 独立 worktree 开发。agent 只读「全局约束」+「任务简报」。

**Goal:** 平台在"解码"之上增加**事件时间统计层**：对解码事件做可配置的时间度量
（如 SPI `spi.transfer` 的 CS 拉低 → 首个 `spi.word` 的首时钟沿延迟），输出统计
（n/min/max/mean/median/p95 + 未匹配计数），并把**两次运行的指标差异**做成
CI 可用的回归对比（`decodehub diff` 扩展）——固件改代码后重新采集即可量化性能差距。

**动机（用户场景）**：SPI 启动时软件操作不当会使 CS 拉低到首 CLK 沿延迟 10µs+，
优化后可 <1µs。需要 `decodehub run` 产出指标、`decodehub diff --perf` 量化前后差距。

**已确认的事实基础**（agent 不必重查）：
- `spi.transfer.t_start` = CS 激活时刻（`t_on`），`spi.word.t_start` = 词首采样沿
  （`protocols/spi/decode.py` 有 CS 区间逐词解码）→ 旗舰指标 **零协议改动可算**。
- 全部协议事件继承 `DecodedEvent(t_start, t_end, kind, label, errors, …)`。
- 挂载点：`app/config.py`（RunSpec.export/render 步骤先例）、`app/runner.py`
  （采集集制品 decoded.json + index.md + summary.json；ADR-025 增量 sink 指纹）、
  `app/diffing.py`（decoded.json 按键逐位对齐、忽略时间戳）、`cli/main.py`
  （validate/run/diff 三命令）、`mcp_server/tools.py`（三阶段渐进披露 6/11/19）。
- encode_spi 目前无 CS 提前拉低参数 → 需加 `cs_lead_clocks`（自家协议允许，默认 0
  不破坏既有用例）。

## Global Constraints（与既往轮次一致）

- 只在分配的 worktree 内工作；共享 venv 跑测试
  （`/Users/andylos/mcp_gen/decoded_all_in_one/.venv/bin/python -m pytest`）；
  禁止 pip install / 改 pyproject / push / 进其他 worktree。
- 基线 main @ 85fdad1：**812 passed, 8 skipped**；结束全量 pytest 全绿。
- 提交规范 feat/test/docs 前缀小步提交；文档中文，风格对齐既有 docs/。
- 诚实报告：unmatched/空指标如实呈现，不编造数字；`raise` 只留给配置错误。

---

## 任务简报：性能度量子系统（单 agent）

**worktree**: `.worktrees/feat-perf-metrics`（分支 `feat/perf-metrics`，基于 main）

### 1. 度量语义（v1，纯函数核心 `src/decodehub/decode/perf.py`）

输入 = 一个报告的事件列表（`list[DecodedEvent]`）+ 指标声明；输出 = 纯结果结构
（含 `schema_version`）。协议无关，不 import 任何具体协议模块。

```toml
[runs.main.perf.metrics.cs_to_first_clk]
from = "spi.transfer"            # 起点 kind（v1 仅精确匹配；"族.*" 通配 YAGNI 明确拒绝）
to = "spi.word"                  # 终点 kind；mode=duration 时必须省略
mode = "first_after"             # first_after | duration | gap
window = "inside"                # first_after 专用：inside=终点须落在 [from.t_start, from.t_end]
                                 #                open=到下一个 from 事件为止（默认 inside）
unit = "us"                      # 输出单位 us/ms/s（内部一律秒）
[runs.main.perf.thresholds.cs_to_first_clk]   # 可选；diff 回归判定用
regress_us = 2.0                 # 两次运行 median 回退超过该值 → REGRESSION（退出码 1）
```

三种 mode 的精确定义：
- `first_after`：对每个 from 事件，在窗口内找 t_start ≥ from.t_start 的**第一个**
  to 事件，值 = `to.t_start − from.t_start`。窗口内无 to → 计入 `unmatched`
  （诚实计数，不造数）。`from.kind == to.kind` 是配置错误（声明期 raise）。
  注意 from 事件本身可能是 to（不同 kind 则无碍）；匹配过的 to 不消耗
  （一个 word 可被多个度量引用，允许）。
- `duration`：每个 from 事件的 `t_end − t_start`。
- `gap`：按 t_start 排序的相邻 from 事件，值 = `t_start[i+1] − t_end[i]`；
  n<2 时指标为空（stats.n=0）。

统计（秒内计算，输出按 unit 换算）：`n`（样本数）、`unmatched`（仅 first_after）、
`min/max/mean/median/p95`。p95 定义 = 排序后索引 `ceil(0.95*n)-1`（nearest-rank，
在 ADR 里写明）。instances 明细（t、值、from_label、to_label）进 perf.json，
md 表只出统计行。

### 2. 配置（`app/config.py`）

`RunSpec` 增 `perf: PerfStep | None`；`_parse_perf` 仿 `_parse_export`（strict keys、
声明期校验：mode 合法、from≠to（first_after）、threshold 键必须在 metrics 里、
unit ∈ {us,ms,s}）。`[runs.X.perf]` 整节缺省 = 不产出 perf 制品。

### 3. 运行产物（`app/runner.py`）

采集集目录下新增：
- `perf.json`：`{"schema_version": "1.0", "run": …, "label": …, "config_sha": …,
  "metrics": {name: {mode/unit/stats…, "instances": […]}}}`（diff 输入，机器可读）；
- `perf.md`：人读表（指标 | mode | n | unmatched | min | median | p95 | max，单位列）；
- `summary.json` 增 `perf` 摘要键（每指标 median/min/max）——纯新增键，不破坏既有消费。
- **增量运行（ADR-025）**：perf 配置必须并入 sink 指纹（改指标配置 → 重算）；
  skipped sink 沿用旧 perf.json（与 decoded.json 同策略）。
- index.md 提及 perf.md（有 perf 配置时）。

### 4. 对比（`app/diffing.py` 或新 `app/perf_diff.py` + `cli/main.py`）

`decodehub diff --perf A/perf.json B/perf.json [--config decodehub.toml]`：
逐指标 old/new 的 median（附 min/max）与 Δ（新−旧，带符号、按 unit）；阈值存在时
回退超限标 `REGRESSION`，全部行呈现后退出码 1（与既有 diff 语义一致：差异即 1）。
无 `--perf` 时命令行为不变（既有 decoded.json diff 不动）。阈值来源 = 配置文件
（`--config`，缺省 ./decodehub.toml；无配置/无该指标阈值 → 只呈现不判定）。
perf.json 结构不合法 → ConfigError（fail fast）。

### 5. 旗舰示例 + 编码器参数（`protocols/spi/encode.py`）

- `encode_spi` 增加 `cs_lead_clocks: int = 0`：CS 激活后先空转 N 个 CLK 低电平周期
  再开始首词（模拟软件在 CS 拉低与启动传输之间的耗时；默认 0 不改变既有波形与测试）。
- `examples/perf-demo/`：`make_captures.py`（同一组 SPI 事务造两份采集：
  slow=cs_lead_clocks 对应 10µs、fast=对应 0.5µs）+ `decodehub.toml`
  （两个 run：slow/fast，perf 配 cs_to_first_clk + gap_transfer + duration_transfer，
  thresholds.regress_us=2.0）+ README 三行说明。
  demo 校验断言（写进集成测试）：fast 的 median(cs_to_first_clk) < 1µs、
  slow 的 median ≈ 10µs、`decodehub diff --perf` 报 REGRESSION 且 Δ≈−9.5µs。

### 6. MCP（`mcp_server/tools.py`）

stage-3（协议锁定后）新增只读工具 `get_perf_metrics(source, metric?, format?)`：
返回当前会话最近一次 run_decode 事件的度量结果（用会话级临时指标或复用
`[runs.X.perf]` 不适用——MCP 无 toml；v1 方案：工具参数直接收 metrics 声明
（dict，同 toml 结构），服务端用同一纯函数计算）。渐进披露工具数 6/11/19→6/11/20，
`tests/mcp/test_progressive_disclosure.py` 断言同步；ADR-028 记录此决定。

### 7. 测试

- 单测（`tests/unit/test_perf.py`）：三种 mode 的精确定义（含窗口边界、unmatched、
  空/gap n<2、from==to 拒绝、p95 nearest-rank 锚点值、单位换算）；
- 配置解析（`tests/unit/test_config_perf.py` 或并入既有）：strict keys、非法 mode、
  threshold 无对应 metric、unit 词表；
- 集成：examples/perf-demo 双采集 run + diff --perf（REGRESSION 判定 + 退出码）；
  增量运行改 perf 配置触发重算（sink 指纹）；
- MCP：新工具出现于 stage-3、stage-1/2 不出现。
- 登记：docs/60-testing.md 矩阵或新节（性能度量 P1–P… 行）；CHANGELOG。

### 8. 文档

- `docs/adr/ADR-028-performance-metrics.md`：动机（固件性能回归场景）、语义定案
  （三 mode、窗口、p95 定义、unmatched 诚实计数、diff 退出码语义）、替代方案
  （为什么做在 app/报告层而非 DAG 节点——事件消费型分析不需要入图；
  与 ADR-015 diff、ADR-025 增量、ADR-026 零侵入的关系）、拒绝项
  （族通配、group_by、histogram 图——下轮）。
- `docs/70-headless-cli.md`：perf 配置节 + diff --perf 用法；README 能力清单加行；
  `docs/42-render.md` 若有产物清单处同步。

### 验收清单

- [ ] 全量 pytest 绿；`decodehub validate` 对 perf 配置声明期校验生效
- [ ] examples/perf-demo 端到端：两 run 产出 perf.json/perf.md，diff --perf 输出
      Δ≈−9.5µs 且 REGRESSION 退出码 1
- [ ] 增量运行改 perf 配置会重算；不改则复用
- [ ] MCP stage-3 出现 get_perf_metrics，工具数测试更新
- [ ] ADR-028 + docs/70 + docs/60 + README + CHANGELOG 齐
- [ ] 最终汇报：改动文件、pytest 真实数字、demo 输出贴片、commit 列表
