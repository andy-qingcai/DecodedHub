# 71 · decodehub.toml 配置参考（逐键详解）

> 本文是 `decodehub.toml` 的**完整参考手册**：每个段落、每个键、每个默认值、
> 每条校验规则，以及"写错了会发生什么"。配合阅读：
>
> - [70-headless-cli.md](70-headless-cli.md) —— 命令行用法速查与 CI 示例
> - [ADR-015](adr/ADR-015-declarative-config-headless-cli.md) —— 为什么设计成这样
> - `examples/complex-project/` —— 一个能直接跑的完整示例项目
>
> 依据的代码：`src/decodehub/app/config.py`（解析与校验的唯一实现）。
> 文档与代码不一致时，以代码报错信息为准——所有校验错误都会列出"可用字段"。

---

## 0. 这份配置是干什么的

decodehub 有两种用法：

| 用法 | 入口 | 适合 |
|---|---|---|
| 交互式 | MCP 工具（LLM 一步步调 ingest → lock_protocol → run_decode） | 探索未知信号、调参数 |
| 批量式 | `decodehub.toml` + 命令行 `decodehub run` | 固件仓库、CI 回归、批处理、多人共享 |

`decodehub.toml` 是批量式的**唯一**配置文件。它把一次解码运行需要的全部决定
提前写死：读哪些文件、在哪些通道上解哪些协议、怎么导出、怎么画图、产物放哪。
写好之后 `decodehub validate && decodehub run` 两条命令跑完，全程不需要 LLM。

**心智模型**——配置文件描述的是一条流水线：

```
磁盘上的采集文件          内部统一数据源            解码任务                产物
captures/*.kvdat  ──绑定──▶  源 la        ──▶  锁：在 la 上解 I2C  ──▶  报告/导出/图
(captures 段)             (decode.sources 段)   (decode.locks 段)      (export/render/naming 段)
```

文件结构也是按这个流水的顺序组织的，从上往下读就是数据流的方向。

---

## 1. 30 秒最小例子

```toml
version = 1

[runs.main]                          # 一次叫 "main" 的运行
profile = "gizmo-v3"                 # 解码定义引用 profiles/gizmo-v3.json 档案
[runs.main.captures]                 # 源别名 → 采集文件
la = "captures/*.kvdat"
```

把它放进项目根目录，`decodehub run` 即可运行。下面逐层展开每个段。

---

## 2. 顶层：`version` 与 `[project]`

文件顶层只允许三个键：`version`、`project`、`runs`。多写任何键都会报错
（严格校验，见 §10）。

### `version`（必写）

```toml
version = 1
```

当前**只支持 `1`**，写其他值加载时直接报错。整数类型。

### `[project]`（可选段）

| 键 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `name` | 字符串 | toml 文件**所在目录的名字** | 项目名，进 index/summary 元数据 |
| `description` | 字符串 | `""` | 人读描述（板卡/固件版本等） |
| `profiles_dir` | 字符串 | `"profiles"` | 档案 JSON 的查找目录（相对 toml 所在目录） |
| `out_dir` | 字符串 | `"reports"` | 产物根目录（相对 toml 所在目录），可被运行级 `out_dir` 或 CLI `--out` 覆盖 |

```toml
[project]
name = "gizmo-v3"
description = "v3 主板 UART/I2C"
profiles_dir = "profiles"
out_dir = "reports"
```

---

## 3. `[runs.<名字>]`：定义一次运行

`[runs.X]` 是配置的核心。**至少要定义一个运行**，可以定义多个相互独立的
run（例如 `runs.ci` 跑全量回归、`runs.debug` 只看一路 UART）。run 名同时是
产物目录名的一级：`<out_dir>/<run名>/...`。

一个 run 段内允许的键共九个：

| 键 | 必需？ | 作用 | 详见 |
|---|---|---|---|
| `profile` | 二选一 | 引用档案 JSON 作为解码定义 | §4.0 |
| `decode` | 二选一 | 内联写解码定义（sources + locks） | §4 |
| `captures` | **必需** | 源别名 → 采集文件路径/glob | §5 |
| `export` | 可选 | 事件导出为 csv/json/md | §6 |
| `render` | 可选 | 时序图/模拟波形图 | §7 |
| `pipelines` | 可选 | 对解码结果再做加工的管线 | §8 |
| `out_dir` | 可选 | 运行级产物根目录（覆盖 `[project].out_dir`） | §9 |
| `set_dir` | 可选 | 采集集子目录模板 | §9 |
| `naming` | 可选 | 产物文件名模板 | §9 |

命令行不指定 `--run` 时：只有一个 run 就自动用它；有多个 run 则必须显式
`--run 名字`，否则报错并列出全部 run 名。

### `profile` 与 `decode`：二选一，不许都不写也不许都写

```toml
[runs.main]
profile = "gizmo-v3"        # 方式一：解码定义在 profiles/gizmo-v3.json 里

[runs.other]                # 方式二：解码定义直接内联在本 toml 里
[runs.other.decode]
# ...
```

- 两种方式**都写** → 报错；
- **都不写** → 报错，提示需要 `profile` 或 `[runs.X.decode]`。

两者解析成**同一个内部模型**（源定义 + 锁清单），所以行为完全等价，选哪种
只是"配置放哪"的偏好：档案可以由 MCP 会话里的 `save_profile` 工具自动生成、
被多个 run 复用、单独提交 review；内联则让团队只维护一个文件。
档案 JSON 的字段结构见 `schemas/profile.v1.schema.json`（IDE 补全用）与
[ADR-009](adr/ADR-009-project-profiles.md)。下文 §4 讲的 `sources`/`locks`
对档案文件同样适用。

---

## 4. `[runs.X.decode]`：内联解码定义

```toml
[runs.X.decode]
[runs.X.decode.sources.<源别名>]     # 数据源定义（必需）
format = "..."
[runs.X.decode.sources.<源别名>.options]
# ...

[runs.X.decode.locks] ...            # 锁清单（可选——但没锁就没解码）
```

段内只允许 `sources` 和 `locks` 两个键。

### 4.1 `sources`：数据源定义（必需）

每个源一个子表，**子表名就是"源别名"**——它会被 `captures`（§5）、
`locks`（§4.2）、导出文件名（§9）全程引用。起有意义的名字（`la`、`scope_ch1`），
不要用 `src1`。

| 键 | 类型 | 含义 |
|---|---|---|
| `format` | 字符串，可省略 | 采集格式键；**省略 = 自动嗅探**（按文件内容猜格式） |
| `options` | 表，可省略 | 该格式的选项（采样率、通道数等），逐格式见下表 |

**显式写 `format` 还是省略？** 省略可以少写字，但个别二进制格式从内容上无法
区分（如 `kingst_bin` 与 `mcu_adc_bin` 都是裸 u16 流），这种必须显式写。
团队协作场景建议显式写——配置即文档。

当前全部格式键与各自 `options`（与适配器声明同源）：

| format 键 | 文件内容 | options 键（类型，说明） |
|---|---|---|
| `kingst_kvdat` | Kingst VIS 工程录制 | `device`（设备显示名，缺省用工程内设备名） |
| `kingst_csv` | Kingst VIS 导出 CSV | `sample_rate`（数字，CSV 不含采样率、仅补录进元数据）、`device` |
| `kingst_bin` | Kingst VIS 裸二进制（与 mcu_adc_bin 无法嗅探区分，**须显式 format**） | `sample_rate`（数字，**必填**，常见 200_000_000）、`n_channels`（整数，缺省 16，通道名 D0..）、`device` |
| `saleae_csv` | Saleae Logic 导出 CSV | `sample_rate`（数字，补录用）、`device` |
| `sigrok_sr` | sigrok 会话文件 .sr | 无选项 |
| `mho98_csv` | RIGOL MHO98 示波器导出 CSV | `name`（模拟通道名覆盖） |
| `mho98_npz` | RIGOL MHO98 导出 npz | `name`（模拟通道名覆盖，缺省文件名前段） |
| `mcu_adc_csv` | MCU ADC 采样的 CSV | `sample_rate`（单列数据、无时间列时必填）、`vref`（ADC 参考电压 V，码值→伏特）、`bits`（整数，ADC 位数，缺省 12）、`name`（通道名，缺省 adc0）、`device` |
| `mcu_adc_bin` | MCU ADC 裸二进制（与 kingst_bin 无法嗅探区分） | `sample_rate`（数字，**必填**）、`vref`、`bits`（缺省 12）、`name`（缺省文件名）、`device` |
| `generic_csv` | 通用 CSV | `device` |

写法示例：

```toml
[runs.main.decode.sources.la]
format = "kingst_csv"                # 省略 options = 信任嗅探

[runs.main.decode.sources.mcu]
format = "mcu_adc_csv"
[runs.main.decode.sources.mcu.options]
vref = 3.3                           # 电压换算：码值 × (vref / 2^bits)
bits = 12
```

未知格式键、未知 options 键都会在加载时报错并列出可用项；必填选项缺失
（如 `kingst_bin` 缺 `sample_rate`）同样在解析期报错。

### 4.2 `locks`：锁清单（核心）

"锁"（lock）= **一条解码任务**："在源 X 上，用协议 P，参数这样配，解！"
这个名字来自 MCP 交互流程里的 `lock_protocol` 工具（把一套解码配置"锁定"，
之后反复解码参数不漂移）。批量运行时，程序把清单里每条锁依次执行：
建解码图 → 解码 → 生成一份报告。

#### 两种写法（同一 run 内只能用其中一种，不可混用）

**表形式**——每源一把锁，键的最后一截直接写源别名：

```toml
[runs.main.decode.locks.la]          # ".la" = 作用在源 la 上
protocol = "i2c"
params = { scl = "D0", sda = "D1" }
```

**数组形式**——一个源任意多把锁，每条自带 `source`：

```toml
[[runs.main.decode.locks]]
source = "la"
protocol = "uart"
name = "uart1"
params = { rx = "D0", baud = 115200 }

[[runs.main.decode.locks]]
source = "la"
protocol = "uart"
name = "uart2"
params = { rx = "D2", baud = 9600 }
```

> 不可混用的原因：TOML 不允许同一个键既是表又是数组。一把锁就用表形式，
> 两把以上就必须整段用数组形式。

#### 每条锁的字段

| 字段 | 必需？ | 说明 |
|---|---|---|
| `source` | 数组形式必需（表形式由键名隐含） | 源别名，必须是 `sources` 里定义过的 |
| `protocol` | **必需** | 协议名：`uart` / `i2c` / `spi` / `i3c` / `avsbus` / `uplink` / `downlink`（以 `decodehub params` 列出的为准，装了外部协议插件会更多） |
| `params` | 可选 | 参数表，见下 |
| `name` | 可选 | 锁实例名；**缺省 = 协议名**；不能含 `|` 字符 |

**`name` 什么时候必须写？** 同一源、同一协议要解多路时（上面两路 UART 的
例子）。它决定报告键和缺省文件名：报告键 = `源别名|name`（如 `la|uart1`），
多报告时的导出文件名 = `events-<源>-<名>.<ext>`（如 `events-la-uart1.csv`）。
此外，**下游管线 tap 它时也用这个名字**（§8）。名字冲突（同源同名）在配置
加载时就报错——运行期报告按这个键索引，重复会静默覆盖，所以声明期直接拒绝。

#### `params` 里能写什么（三类混写）

```toml
params = { scl = "D0", sda = "D1" }                          # ① 通道角色
params = { rx = "UART1_TX", baud = 115200, parity = "N" }    # ① + ② 协议参数
params = { threshold = 1.65, hysteresis = 0.3, baud = 9600 } # ③ 切片参数 + ②
```

1. **通道角色**：每种协议有固定接线角色——`uart`: `rx`；`i2c`: `scl`/`sda`；
   `spi`: `clk`/`mosi`/`cs`（+ 可选 `miso`）；模拟直达协议按各自角色。
   写明角色 = 钉死接线：实际数据里没有这个通道时**开跑前就报错**，而不是
   解出一堆乱码。
2. **协议参数**：波特率、位序、校验……**协议的每个节点参数都可配**（参数
   路由见 ADR-021），可配集合与校验同源。查某个协议的全部可配参数：
   `decodehub params uart`（不带参数列出全部协议）。
3. **切片参数**：**仅当源是模拟波形**（示波器/ADC）而协议是数字协议时需要
   ——模拟信号要先过阈值切片变成 0/1。常用 `threshold`（阈值 V，缺省取波形
   中点）与 `hysteresis`（滞回，抑抖动）。

`downlink` 是唯一的扇入协议：它的 params 里要用 `uplink_source = "<源别名>"`
指明锚（上行）源，程序会自动把上行解码子图克隆进下行锁的图里。

**分层链协议（ADR-027）**：声明了 `upstream` 的协议（纯事件消费者，如将来的
`ipv4`/`smbus`）消费上游协议的事件流，没有通道角色。**上游锁必须同源且先
声明**（清单顺序即应用顺序，声明期即校验链序）；同源多把上游锁时用
`{上游协议}_source` 指定实例（唯一时可省，命中后自动物化进 params）：

```toml
[[runs.main.decode.locks]]
source = "la"
protocol = "ethernet"                  # 底层：先锁
params = { tdp = "TD+", tdm = "TD-" }

[[runs.main.decode.locks]]
source = "la"
protocol = "ipv4"                      # 链式：消费 ethernet.frame 事件
# params 缺省 = 同源唯一的 ethernet 锁；多把时写 ethernet_source = "la|ethernet1"
```

各层报告独立存在（`la|ethernet`、`la|ipv4`……），链式节点只消费匹配自己的
上游事件 kind，其余丢弃。重锁上游后下游链在下次解码时自动重克隆上游子图
（不静默过期，ADR-027）；增量运行时上游参数变化连带重算下游 sink。

#### 声明期校验（写错立刻报，不会跑一半才炸）

- 未知字段（含拼写错误）→ 报错并列出可用字段；
- 缺 `protocol` → 报错；
- `name` 含 `|` → 报错；
- 同源同名锁（含"都没起名导致都缺省成协议名"）→ 报"协议锁声明冲突"；
- 引用了 `sources` 里不存在的源别名 → 运行前报错；
- 分层链锁的上游未定位 / 未先声明 → 报"分层链锁声明无效"（链序错误，
  ADR-027）。

不写 `locks` 不报错（只采集不解码是合法的），但通常不是你想要的。

---

## 5. `[runs.X.captures]`：把源绑定到实际文件（必需段）

```toml
[runs.main.captures]
la = "captures/*.kvdat"        # glob：命中几个跑几个
scope = "captures/ref.npz"     # 单文件
mcu = "captures/mcu_*.csv"
```

规则：

- **键 = 源别名**，必须与 `decode.sources`（或档案里的 sources）**恰好一一
  对应**：多出别名的绑定、缺绑定的源都在加载时报错（缺失的报错信息会提示用
  `--capture 源=路径` 补）。
- 路径**相对 toml 文件所在目录**；支持 `*` `?` `[...]` 通配符；**绝对路径
  不允许带通配符**（直接报错）。
- 命中的文件必须存在，一个没命中就整体报"采集文件未命中"并列出各别名的
  展开情况——宁可失败也不静默跳过。

### 批量语义（一次跑一组文件）

glob 命中多文件的别名是**主变量**（文件按名字典序展开），命中单文件的别名
**自动广播**（每个采集集复用同一个文件）：

```text
la   = "captures/la_*.csv"      → 命中 la_a.csv, la_b.csv   （主变量，2 个）
mcu  = "captures/mcu_a.csv"     → 1 个，广播到两个采集集
结果：两个采集集，label 分别为 "001_la_a"、"001_la_b"
```

约束：**两个以上别名同时命中 >1 个文件时数量必须相等**，否则报错
（宁可不猜，也不做隐式笛卡尔积）。想组合不同维度就拆成多个 run，或用
CLI `--capture 别名=路径` 显式指定。

**label（采集集目录名）**：单采集集 = 文件词干（如 `la_a`）；批量 = `序号_词干`
（如 `001_la_a`），序号保证两次运行的目录顺序一致——这是 diff（§12）能按位
对齐的前提。

---

## 6. `[runs.X.export]`：事件导出（可选）

```toml
[runs.main.export]
formats = ["csv", "md"]        # ⊆ {csv, json, md}，顺序即导出顺序
# source = "la"                # 可选：只导这个源（的锁）
# protocol = "i2c"             # 可选：只导这个协议（实例名）
```

| 键 | 类型 | 说明 |
|---|---|---|
| `formats` | 字符串数组 | 可用值固定为 `csv` / `json` / `md`（派生自导出格式注册表，ADR-019）。每个 sink × 每个格式导出一个文件 |
| `source` | 字符串，可选 | 过滤：只导出来自该源的报告。**注意：一旦设置了 source/protocol 过滤，文件名固定为 `events.<ext>`**（语义变为"导出单个指定的东西"） |
| `protocol` | 字符串，可选 | 过滤：只导该协议（写锁实例名或协议名） |

不写 `export` 段 = 不导出事件文件。但无论怎么配，**`decoded.json` 都恒产生**
——它是全量事件的机器汇总，`decodehub diff` 和增量运行都靠它，不受
`formats` 影响。

---

## 7. `[runs.X.render]`：渲染成图（可选）

```toml
[runs.main.render]
timing = true                  # 数字时序图（每个数字/切片 sink 一张 PNG）
analog = true                  # 模拟波形图（每个模拟源一张 PNG，叠加事件 span）
t_min = 0.0                    # 可选：只画时间窗 [t_min, t_max]（秒）
t_max = 0.002
max_frames = 60                # 单图最多标注的事件数（≥1，缺省 60；超出的聚合为"…N 帧"）
dpi = 150                      # 出图 DPI（≥50，缺省 150）
```

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `timing` | 布尔 | `false` | 数字协议时序图：通道方波 + 每帧事件色块（按 `ann_class` 着色）+ 帧序号 |
| `analog` | 布尔 | `false` | 模拟波形图：电压曲线 + 阈值线（有切片时）+ 事件色块 |
| `t_min` / `t_max` | 数字 | 全程 | 时间窗（秒），两键可单独给 |
| `max_frames` | 整数 ≥1 | 60 | 图上最多逐个标注的事件 span 数 |
| `dpi` | 整数 ≥50 | 150 | 分辨率；文件超 600KB 会自动降一次 dpi 重画 |

数字源画时序图；模拟源走阈值切片的（params 里有 threshold）也画时序图；
纯模拟直达协议（uplink）画模拟图。图形细节见 [42-render.md](42-render.md)。

---

## 7.5 `[runs.X.perf]`：性能度量（可选，ADR-028）

声明**事件时间统计指标**后，每个采集集目录额外产出 `perf.json`（机器可读，
含逐次 instances 明细与 `config_sha`）与 `perf.md`（人读统计表），`summary.json`
每 outcome 增 `perf` 摘要键；`decodehub diff --perf` 对比两次运行并按阈值判
REGRESSION。整节缺省 = 不产出 perf 制品。

```toml
[runs.main.perf.metrics.cs_to_first_clk]   # 指标名（自取，thresholds 引用它）
from = "spi.transfer"                      # 必填：起点事件 kind（精确匹配，禁通配）
to = "spi.word"                            # first_after 必填且 != from；duration/gap 禁写
mode = "first_after"                       # 必填：first_after | duration | gap
window = "inside"                          # 可选（仅 first_after）：inside | open，缺省 inside
unit = "us"                                # 可选：us | ms | s，缺省 "us"
[runs.main.perf.thresholds.cs_to_first_clk]  # 可选：仅 diff --perf 回归判定用
regress_us = 2.0                           # 必填且 > 0：median 回退超 2µs → REGRESSION
```

三种 mode 的精确定义：

| mode | 值 | 备注 |
|---|---|---|
| `first_after` | 每个	from 事件到窗口内**第一个** `t_start >= from.t_start` 的 to 事件：`to.t_start − from.t_start` | 窗口 `inside` = `[from.t_start, from.t_end]`（闭区间）；`open` = `[from.t_start, 下一个 from.t_start)`（半开，末尾无上界）。窗口内无 to → 计入 `unmatched`；匹配**不消耗** to 事件 |
| `duration` | 每个	from 事件的 `t_end − t_start` | 省略 `to` 与 `window` |
| `gap` | 按 (t_start, t_end) 排序的相邻 from 事件：`t[i+1].t_start − t[i].t_end` | n<2 → 空指标（n=0）；负值照实输出 |

统计输出：`n / unmatched / min / mean / median / p95 / max`；**p95 用 nearest-rank**
（升序第 `ceil(0.95·n)` 个，不插值）。校验规则：未知键即报错；`thresholds` 的键
必须已在 `metrics` 里声明；`from == to`（first_after）、duration/gap 多写
`to`/`window`、族通配 `族.*`、`regress_us <= 0` 都是声明期错误。

归属规则（v1）：指标只消费**协议锁报告**的事件（管线 sink 不参与，避免过滤
管线重复计数）；from kind 命中 0 份报告 = 空统计如实呈现，命中多份 = 报错拒绝
猜归属（请拆 run）。增量运行下 perf 配置并入每个 sink 的指纹：改指标/阈值 →
全部重算；不改 → 旧 perf.json 原地沿用。对比用法见
[70-headless-cli.md](70-headless-cli.md) 的「性能度量与回归对比」与
[ADR-028](adr/ADR-028-performance-metrics.md)。

---

## 8. `[runs.X.pipelines]`：管线——对解码结果再加工（可选）

管线 = **tap 一个上游锁（或另一条管线）的事件流，串一条通用节点链，产出一个
独立的报告/导出/图**。典型用途："总线解码 → 只挑传输帧 → 按字段规格切开寄存器
和值"，各产物独立命名、独立进增量指纹。

```toml
[runs.main.pipelines.frames]           # 管线名（报告键 = 源|管线名）
tap = "uart"                           # 上游：该源唯一的 uart 锁（唯一时可省源名）
chain = [
  { type = "event_filter", kinds = ["uart.frame"] },
]
```

### `tap`：接在谁后面（三种写法）

| 写法 | 含义 |
|---|---|
| `"uart"` | 该**源**上唯一的 uart 锁（一个 run 每源每协议通常只有一把锁，此时最简洁） |
| `"la\|uart1"` | 完整写法：源别名 `|` 锁实例名（同源同协议多把锁时必须这样写） |
| `"uart1_head"` | **链上链**：tap 另一条管线（管线名），先跑上游管线再跑本管线 |

### `chain`：非空节点数组，每步 `{ type = "...", 参数... }`

两种参数写法等价、可混用在不同步骤里（同一步骤内不可混用）：

```toml
chain = [
  { type = "event_filter", kinds = ["uart.frame"] },                  # 扁写（推荐）
  { type = "event_filter", params = { has_errors = true } },          # 嵌套写
]
```

扁写时 `type` 之外的键就是节点参数；写了 `params` 子表又同时平铺其他键 → 报错。

当前可用的链节点（参数与校验同源，`decodehub params` 亦可查）：

**`event_filter` —— 事件过滤**（四个条件与逻辑，全部可选、同时生效）

| 参数 | 类型 | 说明 |
|---|---|---|
| `kinds` | 字符串数组 | 保留哪些事件类型（如 `["i2c.transfer"]`）；空 = 全部 |
| `t_min` / `t_max` | 数字（秒） | 时间窗（按事件起始时刻过滤） |
| `has_errors` | 布尔 | `true` 只看带错误的事件；`false` 只看干净事件；不写 = 全部 |

**`field_split` —— 按字段规格切开报文载荷**（六原语 Kaitai 风格，详见
[43-field-spec-guide.md](43-field-spec-guide.md)）

| 参数 | 类型 | 说明 |
|---|---|---|
| `spec` | 表 | 内联字段规格（`seq = [{ id = "reg", type = "u8" }, ...]`）；优先于 `spec_name` |
| `spec_name` | 字符串 | 已注册规格名（协议包里 `register_fields` 注册的） |
| `protocol` | 字符串 | 载荷提取协议族；不写 = 按事件 kind 前缀自动判断 |
| `kinds` | 字符串数组 | 只切分这些事件；空 = 全部带载荷事件 |

```toml
# 内联 spec 示例：I2C 传输载荷 = 寄存器地址 u8 + 值 u8
[runs.main.pipelines.i2c_fields]
tap = "la|i2c"
[[runs.main.pipelines.i2c_fields.chain]]
type = "field_split"
kinds = ["i2c.transfer"]
[runs.main.pipelines.i2c_fields.chain.spec]
seq = [ { id = "reg", type = "u8" }, { id = "val", type = "u8" } ]
```

> TOML 语法注意：`spec` 较长时用子表形式（如上，子表附着最近的 `[[chain]]`
> 元素）；单行也能塞进行内表。

### 管线命名约束与 tap 定位规则

管线名会进报告键（`源|管线名`），因此**与锁实例名同名会报"管线名声明冲突"**
——同键会互相覆盖。

`tap` 按"完整键 `源|名` → 协议/管线名 → 源别名"的顺序匹配，且**只能指向
绑定时已存在的锁或管线**：定位不到或命中多个（如协议名写了但该 run 里有
两把同名协议锁）都会在绑定时报错并列出可选项；不写 `tap` 时仅当工程里恰好
只有一把锁才合法。由于只能 tap 已存在的上游，链上链天然成环不了——想成环
会在绑定时就得到"无法唯一定位"的报错。

---

## 9. `[runs.X.naming]`、`out_dir`、`set_dir`：产物落位（可选）

产物目录布局：

```text
<out_dir>/                       ← [project].out_dir（缺省 reports/）
└── <run名>/                     ← [runs.X.out_dir] 可覆盖前者；CLI --out 再覆盖后者
    ├── index.md                 ← 运行索引（人读）
    ├── summary.json             ← 运行汇总（CI 读）
    └── <set_dir>/               ← 采集集子目录，缺省 {label}
        ├── decoded.json         ← 机器汇总，恒产生
        ├── events*.csv|json|md  ← 每 sink 每格式一个文件
        └── timing_*.png / analog*.png
```

### `[runs.X].out_dir` / `set_dir`

- `out_dir`：字符串，运行级产物根目录（相对 toml 所在目录）。优先级：
  CLI `--out` > `[runs.X].out_dir` > `[project].out_dir`。
- `set_dir`：采集集子目录模板，占位符只允许 `{label}` 和 `{run}`，
  如 `"sets/{label}"`。缺省就是 `{label}`。

### `[runs.X.naming]`：文件名模板（ADR-024）

六个键，各自有**封闭的占位符白名单**——用了白名单外的占位符（含拼写错误）
在加载时报错，绝不静默落成字面花括号文件名：

| 键 | 可用占位符 | 缺省行为（不写该键时） |
|---|---|---|
| `decoded` | `{label}` `{run}` | `decoded.json` |
| `events` | `{source}` `{protocol}` `{ext}` `{label}` `{run}` | 智能：单 sink → `events.<ext>`；多 sink → `events-<源>-<名>.<ext>`（"名"= 锁实例名，没起名时 = 协议名） |
| `timing` | `{source}` `{protocol}` `{n}` `{label}` `{run}` | `timing_{n}.png`（`{n}` = sink 在全量清单中的序号，跨运行稳定） |
| `analog` | `{source}` `{channel}` `{n}` `{label}` `{run}` | 智能命名（含源别名/通道名/序号） |
| `index` | `{run}` | `index.md` |
| `summary` | `{run}` | `summary.json` |

```toml
[runs.explore.naming]
events = "exp-{source}-{protocol}.{ext}"
timing = "pic_{source}_{protocol}.png"
```

**命名模板是增量指纹的一部分**（ADR-025）：改模板 = 产物形态变了 =
下一次 `--incremental` 全量重算。这是刻意的——产物名属于"这批产物是什么"
的一部分。

---

## 10. 校验总则：严格键 + 快速自查

**每一层都严格校验未知键**：`[project]`、`[runs.X]`、`sources`、`locks`、
`export`、`render`、`naming`、`pipelines`、chain 步骤，写错任何键（绝大多
数是拼写错误）都会报 `未知字段 'xxx'（可用: [...]）`，并把正确选项列出来。
校验全部发生在**解析期**——配置有错就不会开始解码，不会产出半套产物。

快速语法检查（不装 CLI 也行）：

```bash
python -m decodehub.app.config decodehub.toml
# 输出每个 run 的 profile 来源与采集集数量，最后打印 OK
```

正式校验（含档案白名单复核、采集绑定检查，不解码）：

```bash
decodehub validate            # CI 的第一道防线，退出码非 0 即配置不合法
```

---

## 11. CLI 命令与配置的配合

```bash
decodehub params [协议名]          # 列出协议全部可配参数（写 locks.params 前先查这个）
decodehub validate [配置路径]      # 校验配置/档案/采集绑定，不解码
decodehub run [配置路径]           # 跑全部采集集
decodehub run --run main \        # 多 run 时必填
    --capture la=path/x.kvdat \   # 临时替换单个源的文件绑定
    --out other_reports \         # 临时换产物目录
    --fail-fast                   # 采集集失败时中止（默认失败也继续跑完）
decodehub run --incremental       # 增量：只重算输入/配置有变化的 sink（ADR-025）
decodehub diff A/decoded.json B/decoded.json --out diff.md
```

- 配置路径缺省 `./decodehub.toml`；退出码：`0` 成功 / `1` 语义失败
  （校验不过、有采集集失败、diff 有差异）/ `2` 用法错误。
- **增量运行**：每个 sink（一把锁或一条管线）按依赖闭包指纹判定新鲜度 =
  源文件内容哈希 + 锁参数/实例名 + 管线链定义 + naming/export/render 配置 +
  decodehub 版本。未变的 sink 原地沿用旧产物；改上行数据会连带重算锚定了
  它的下行锁。指纹与产物清单记在采集集目录的 `manifest.json`（每次 run 都写）。
- **与 MCP 的关系**：`decodehub run` 的每一步等价于 MCP 工具
  `open_project → run_decode → export_events / render_timing`——两条入口共享
  同一应用层。推荐工作流：MCP 交互调好参数 → `save_profile` 固化档案 →
  toml 里 `profile = "..."` 引用，CI 批量复跑。

---

## 12. 常见报错速查

| 报错关键字 | 原因 | 修法 |
|---|---|---|
| `未知字段 'xxx'（可用: ...）` | 键名拼写错误 / 写错了层 | 按提示的可用列表改 |
| `profile 与 decode 内联定义二选一` | 两个都写了 | 删一个 |
| `需要 profile ... 或 [runs.X.decode]` | 两个都没写 | 补一个 |
| `协议锁声明冲突` | 同源同实例名的锁（常见：两把锁都没写 `name`，缺省撞成同名协议名） | 给每把锁起不同的 `name` |
| `管线名声明冲突` | 管线名与锁实例名同名 | 改管线名 |
| `分层链锁声明无效`（链序错误/上游未定位） | 声明了 `upstream` 的协议：上游锁不同源、未声明或未先声明（ADR-027） | 先写上游锁，再写链式锁；同源多把上游锁时在 params 里写 `{上游}_source` |
| `实例名不能含 '|'` | name 用了保留分隔符 | 换字符 |
| `采集文件未命中` | 路径写错 / glob 没命中 / 相对基准搞错 | 路径相对 toml 所在目录；先 `ls` 验证 glob |
| `批量采集数量不一致` | 两个 glob 命中数不同且都 >1 | 数量对齐，或拆 run / 用 `--capture` |
| `绝对路径不支持通配符` | glob 用了绝对路径 | 换相对路径或去掉通配符 |
| `captures 里的别名 ... 未在源定义中` / `源 ... 没有采集文件绑定` | captures 与 sources 不一一对应 | 两边对齐 |
| `未知导出格式` | formats 写了 csv/json/md 之外的值 | 只用这三个 |
| `未知占位符` | naming/set_dir 模板用了白名单外的 `{...}` | 见 §9 占位符表 |
| `不支持的配置版本` | version 不是 1 | `version = 1` |
| 解码参数报 `未知参数` | params 键不是该协议节点参数 | `decodehub params 协议名` 查 |

---

## 13. 完整带注释示例

下面是一个覆盖全部主要特性的骨架（可运行的完整版在
`examples/complex-project/decodehub.toml`，含 4 源 8 管线）：

```toml
version = 1

[project]
name = "gizmo-v3"
out_dir = "reports"

# ── 运行一：内联定义，LA 四总线 + 示波器下行锚定 ──
[runs.explore]
[runs.explore.decode.sources.la]
format = "kingst_csv"
[runs.explore.decode.sources.scope_dl]
format = "mho98_npz"

[[runs.explore.decode.locks]]
source = "la"
protocol = "i2c"
params = { scl = "I2C_SCL", sda = "I2C_SDA" }

[[runs.explore.decode.locks]]
source = "la"
protocol = "uart"
name = "uart1"                                   # 同源同协议第二路必须起名
params = { rx = "UART1_TX", baud = 115200 }

[[runs.explore.decode.locks]]
source = "scope_dl"
protocol = "downlink"
params = { uplink_source = "scope_ul", fc_nominal = 263000 }   # 扇入锚定上行

[runs.explore.captures]
la = "captures/la_*.csv"                         # 批量：两个文件 → 两个采集集
scope_dl = "captures/scope_dl.npz"               # 单文件广播

[runs.explore.export]
formats = ["csv", "md"]
[runs.explore.render]
timing = true
[runs.explore.pipelines.uart1_frames]            # 管线：只留干净帧
tap = "la|uart1"
chain = [{ type = "event_filter", kinds = ["uart.frame"], has_errors = false }]

# ── 运行二：引用档案，重复调试形态 ──
[runs.repeat]
profile = "repeat-mcu"                           # profiles/repeat-mcu.json
[runs.repeat.captures]
mcu = "captures/mcu_*.csv"
[runs.repeat.export]
formats = ["csv"]
```

---

## 14. 设计原则备忘（为什么长这样）

- **严格校验、宁报不错**：未知键、数量不匹配、名字冲突全在解析期拒绝；
  运行期字典按键索引，任何"重复即静默覆盖"的形态都在声明期堵死（ADR-023）。
- **单一登记点，其余派生**：可用格式来自适配器注册表、可用协议来自协议
  插件注册表、可用导出格式来自导出注册表、参数文档来自节点 PARAMS——
  本文列的枚举可能随插件增加而变，以 `decodehub params` 与报错提示为准。
- **产物名确定性**：默认命名不含时间戳，重复运行幂等覆盖——这是增量运行
  "原地沿用"语义的前提（ADR-024/025）。
- **档案与 toml 分工**：档案固化"源 + 锁 + 通道角色"（接线防线），toml 负责
  文件绑定与产物布局（ADR-009/015）。
