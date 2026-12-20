# ADR-028: 性能度量层——事件时间统计与两次运行的回归对比（perf）

日期: 2026-12-20
状态: 已接受
关联: ADR-015（声明式配置与 headless CLI/diff）、ADR-025（增量运行 sink 指纹）、
ADR-026（协议目录自描述/零侵入）、ADR-019（管线组合）、ADR-004（错误是事件不是异常）

## 背景

用户场景：SPI 启动时软件操作不当会使 **CS 拉低到首 CLK 沿延迟 10µs+**，优化后
可 <1µs。平台已有的对比（`decodehub diff`，ADR-015）比"事件内容序列"且**忽略
时间戳**——时序行为的变化（延迟、间隔、抖动）恰恰不在其对比范围；固件改代码
后重新采集，没有量化手段回答"快了多少/慢了多少"。

前置事实（已核实，零协议改动可用）：`spi.transfer.t_start` = CS 激活时刻
（t_on），`spi.word.t_start` = 词首采样沿（`protocols/spi/decode.py` 按 CS 区间
逐词解码）；全部协议事件继承 `DecodedEvent(t_start, t_end, kind, label, …)`。
旗舰指标 CS→首CLK 延迟因此对任意协议形状通用——只需要 kind 名。

## 决策

1. **纯函数核心 `decode/perf.py`，协议无关**：输入一份报告的事件列表
   （`DecodedEvent`）+ 指标声明，输出含 `schema_version` 的纯结果结构。
   不 import 任何具体协议模块（kind 是精确匹配的字符串），不感知会话/图/toml
   ——四个挂载点（config/runner/diff--perf/MCP 工具）都是它的调用方，共享同一
   份 `parse_metric_spec` 校验与 `compute_metric` 计算（单一权威，无第二实现）。
2. **三种度量，语义钉死**（v1）：
   - `first_after`：对每个 from 事件，在窗口内找 `t_start ≥ from.t_start` 的
     **第一个** to 事件，值 = `to.t_start − from.t_start`。窗口 `inside` =
     `[from.t_start, from.t_end]`（闭区间）；`open` = `[from.t_start, 下一个
     from.t_start)`（半开区间；最后一个 from 无上界）。窗口内无 to → 计入
     `unmatched`（**诚实计数，不造数**）。匹配不消耗 to 事件（一个 word 可被
     多个指标/多个重叠 from 引用）。`from == to` 是声明期配置错误。
   - `duration`：每个 from 事件的 `t_end − t_start`。
   - `gap`：按 (t_start, t_end) 排序的相邻 from 事件，值 = `t[i+1].t_start −
     t[i].t_end`；n<2 时指标为空（stats.n=0）。负值照实输出（语义是定义，
     不做纠错）。
3. **统计**：秒内计算、按 `unit`（us/ms/s）换算输出；`n/unmatched/min/max/
   mean/median/p95`。**p95 = nearest-rank**（升序第 `ceil(0.95·n)` 个，索引
   `ceil(0.95·n)−1`）——不插值，n=20 的 p95 是第 19 个值；median 偶数样本取
   中间两数平均。perf.json 数值按 9 位有效数字确定性舍入（清洗浮点尘埃，文件
   可 diff）。`instances` 明细（t、值、from_label、to_label）进 perf.json，
   perf.md 只出统计行。
4. **配置（ADR-015 的 RunSpec 扩展）**：`[runs.X.perf.metrics.<名>]` 声明指标
   （from/to/mode/window/unit，严格校验），`[runs.X.perf.thresholds.<名>]`
   声明 `regress_us`（可选，仅 diff 回归判定用；键必须已在 metrics 里）。
   整节缺省 = 不产出 perf 制品（纯增量，不破坏既有配置）。
5. **运行产物（采集集目录）**：`perf.json`（机器可读：schema_version/run/label/
   **config_sha**/metrics+instances，diff --perf 的输入）+ `perf.md`（人读统计
   表）；`summary.json` 每 outcome 增 `perf` 摘要键（每指标 median/min/max，
   纯新增键）。index.md 有 perf 配置时提及 perf.md。
6. **取数范围与归属**：指标只消费**协议锁报告**的事件——管线 sink 不参与
   （它是上游事件的过滤/派生视图，混入会重复计数）；每个指标的 from kind 须
   恰命中一把锁报告：0 命中 = 空统计如实呈现（如本次采集无该事件），>1 命中 =
   ConfigError 拒绝猜归属（跨 sink 时间轴不保证同源，ADR-008 v1.2）。跳过的
   sink（增量沿用旧 decoded.json）经基座字段还原后参与度量。
7. **增量（ADR-025 扩展）**：perf 配置并入**每个 sink 的指纹**——改指标/阈值
   → 全部 sink 失效重算（解码确定且便宜，正确性优先于最小重算面）；全部 sink
   跳过 → 旧 perf.json 原地沿用（事件未变，结果必然相同），摘要从旧文件读取。
8. **`decodehub diff --perf A/perf.json B/perf.json [--config …]`**：逐指标
   old/new 的 median（附 min/max、n、unmatched）与 **Δ = 新−旧**（带符号，按
   指标 unit 显示、内部换算成秒比较）。配置声明了阈值的指标，**新 median 比
   旧 median 回退（增大）超过 `regress_us` → 该行标 REGRESSION**；阈值来源 =
   配置文件（新 B run 的 thresholds 优先，缺项回退旧 A run；无配置/无该指标
   阈值 → 只呈现不判定）。退出码与 ADR-015 diff 同语义：**差异即 1**（含
   REGRESSION、仅单侧有的指标），全部一致 0。perf.json 结构不合法 →
   ConfigError（fail fast，不做容错对比）。两侧 `config_sha` 不一致 → 表格
   下方明示提示（指标定义可能已变）。**注意方向语义**：优化（新更快）时 Δ 为
   负、不判 REGRESSION——回归判定是方向性的（增大即回退）；需要"改进超阈值
   也算差异"的场景由"差异即 1"覆盖。
9. **MCP（stage-3 只读工具 `get_perf_metrics`）**：MCP 无 toml，指标声明由工具
   参数直接给出（dict，同 toml 结构），经同一 `parse_metric_spec` 校验、同一
   `compute_metric` 计算；`format=md` 统计表 / `json` 含 instances。渐进披露
   工具数 6/11/19 → **6/11/20**。
10. **旗舰示例**：`encode_spi` 增 `cs_lead_clocks: int = 0`（CS 激活后 CLK 保持
    空闲电平空转 N 个位时钟再开始首词；lead 期间无边沿、解码透明；默认 0 不改
    变既有波形与测试）。`examples/perf-demo/`：同一组 SPI 事务造 slow（≈10µs）
    / fast（≈0.5µs）两份采集，`diff --perf` 实测 Δ=−9.5µs（slow→fast）/Δ=+9.5µs
    + REGRESSION（fast→slow），退出码 1。

## 备选方案

| 方案 | 否决理由 |
|---|---|
| 做成 DAG 节点/管线节点（入图） | 事件消费型统计不需要类型化端口与记忆化；报告层纯函数零图开销、四个入口直接复用；入图反而要为"事件→统计"造一种新端口类型（ADR-020 语义不匹配） |
| 时序差异并入既有 decoded.json diff | ADR-015 diff 的价值恰在忽略绝对时刻；混入时间会话每次采集全量报差异，噪声淹没内容回归 |
| 指标声明放进 Profile（档案） | perf 是产物管线配置（输出什么分析），不是解码定义（源+协议锁）——与 export/render 同层 |
| 族通配 `族.*` | v1 无需求证明；通配让"命中哪份报告"更含糊，明确拒绝（`parse_metric_spec` 报错）留待下轮 |
| group_by / per-source 指标 | 同一 from kind 命中多报告时 v1 直接拒绝并给出拆 run 建议；等真实需求出现再定语义 |
| histogram 图 / perf 渲染 | 拒绝项（下轮）；perf.md 统计表 + perf.json 明细已覆盖 CI 场景 |
| p95 线性插值 | nearest-rank 无参数、可解释、跨语言实现一致；插值在 n 小时产生"测不出来的分位数" |
| 阈值内嵌在 diff 命令行参数 | 阈值是团队约定（code review 对象），属于 decodehub.toml；命令行只传路径 |
| 回归判定不分方向（|Δ| 超阈值即 REGRESSION） | "回退"语义是方向性的；改进被标 REGRESSION 是误导。改进/退化的整体差异由退出码 1 承载 |

## 后果

- 正面：固件性能回归首次可量化、可进 CI（`validate → run → diff --perf` 三条
  命令）；指标语义/校验/计算全库只有一份（toml 与 MCP 共享）；perf.json 带
  config_sha，"对比依据什么配置"可审计；增量改配置自动重算；零协议改动——
  任何协议的事件 kind 都能声明指标。
- 负面：perf 配置并入全部 sink 指纹，改指标会触发全量重解码（可接受：解码
  确定且秒级）；多报告同 kind 场景（如同源两把 SPI 锁）v1 拒绝而非路由；
  diff --perf 只看 median 判定，分布形态变化（p95 涨而 median 平）不触发
  REGRESSION——但 min/max/p95 全部呈现在行里，人眼可查。

## 拒绝项（下轮再议）

族通配（`族.*`）、group_by（按源/按报告分组）、histogram 分布图、perf 制品的
命名模板（当前固定 perf.json/perf.md）、改进方向阈值（`improve_us`）。
