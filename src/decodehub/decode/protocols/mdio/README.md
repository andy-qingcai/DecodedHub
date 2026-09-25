# MDIO 协议模块（`decode.py` / `encode.py`）

> IEEE 802.3 SMI 管理接口（以太网 PHY 双线管理，Clause 22 + Clause 45）。
> 解码吃数字跳变流（DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_mdio_roundtrip.py`，矩阵 M1–M5 见 docs/60-testing.md）。

## 信号模型

两线：**MDC**（station 管理 entity 驱动的时钟）+ **MDIO**（双向数据，MSB 先行）。
MDIO 在 MDC **上升沿**被采样、沿间电平不变；**MDC 占空比不假设**（解码只取
上升沿序列）。空闲/前导电平：MDIO 高（主机持续驱动 1）。

一帧 = preamble（spec 32×1，可缺省）+ 32 个帧位，全部 MSB 先行：

| 段 | 位数 | 驱动方 | 内容 |
|---|---|---|---|
| preamble | 0–32+ | 主机 | 连续 1（≥`min_preamble_bits` 才认帧头） |
| ST | 2 | 主机 | CL22=`01` / CL45=`00`（首位恒 0，即帧头锚点） |
| OP | 2 | 主机 | CL22：01=写 / 10=读；CL45：00=address / 01=写 / 11=读 / 10=postread |
| 地址 | 10 | 主机 | CL22：PHYAD[4:0]+REGAD[4:0]；CL45：PRTAD[4:0]+DEVAD[4:0] |
| TA | 2 | 主机或 Z | 写/address：主机继续驱动规范值 `10`；读/postread：两周期 turn-around（Z） |
| DATA | 16 | 写=主机 / 读=从机 | CL45 address 帧的 16 位为寄存器指针值 |

**三态（TA 的 Z）简化**：数字采集里 Z 呈上拉后的 1 或悬空电平，被动端不可
区分；解码按「读方向翻转点」推断——读类帧（read/postread）的 OP 完成后两
个采样点一律视为 turn-around 跳过不取值，其后 16 位归从机。写类帧 TA 照常
采样并校验规范值 `10`。Clause 45 的 address 帧后跟同 DEVAD 的数据帧——
被动端只见两个独立帧，各自成 `mdio.transfer` 事件（消费方按 op="address"
与其后同 PRTAD/DEVAD 的数据帧配对）。

## 编码器（encode.py）

语义事务列表 `(op, addr1, addr2, data)`（或等义 dict，可带单项扰动键）→ 逐
时钟展开为电平段，仅记录**变化沿** → `DigitalWave.from_segments` 压缩。每
时钟 = MDC 下降沿驱动本位 + 半周期后上升沿（即解码采样点）。**往返简化：
无真实三态**——读类帧 TA 按上拉 1 驱动、数据段以期望读值（`read_values`
按读帧顺序消费，缺省用事务自带 data 字段）由"从机"持续驱动；address 帧
与数据帧是两个独立事务。扰动参数：`st_error`（翻转 ST 第二位 → 非法 ST）、
`op_error`（翻转 OP 第二位 → CL22 非法 OP）、`ta_error`（主机 TA 翻为 00 →
TA 校验失败）、`jitter_ui`（每沿 ±0.2 UI 交替代动，确定性、无随机数）、
`preamble`（0 = 无前导帧）、`idle_bits`（帧间空闲 1 时钟）。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：取 MDC 上升沿得到采样点序列，逐点 `level_at`
读 MDIO，跑六态状态机 HUNT → ST(2) → OP(2) → ADDR(10) → TA(2) → DATA(16)：

1. **帧头锚定**：HUNT 态计连续 1 游程（候选 preamble）；游程 ≥
   `min_preamble_bits` 后的首个 0 即 ST 首位（两种 clause 的 ST 首位恒 0），
   事件 `t_start` = 游程起点、`preamble_len` = 游程长度（状态机精确计数，
   上一帧已消费的尾随数据 1 不计入）。`min_preamble_bits=0` 容忍无 preamble：
   任意 0 位皆候选帧头（误候选由 OP/TA 校验拦截，见下）。
2. **ST/OP 校验**：ST 次位定 clause（auto：1→CL22、0→CL45）；强制 `clause`
   时另一种 ST 记 `st` 错误告警并回 HUNT（重同步恢复点 = 下一候选 preamble
   或下一合法 ST 序列）。CL22 OP ∈ {01,10} 之外记 `op` 告警并回 HUNT
   （CL45 四个 OP 编码均合法）。**已知边界**：auto 模式下 ST 位受损无法检出
   （`00` 同是合法 ST，CL22 帧会被误路由为 CL45 帧——两帧等长，下一帧
   preamble 自然重锚，行为由 M9 钉死）。
3. **TA**：写类帧（write/address）采样两位、非 `10` 记 `ta` 错误字段（常是
   误对齐信号，数值照常解出）；读类帧（read/postread）跳过两个采样点。
4. **截断**：采集结束仍有半帧 → ADDR 之后为带 `truncated` 的 `mdio.transfer`
   （data=None），ST/OP 相为 `mdio.warn`+`truncated`（swd 先例）。
5. 全部数值字段照常解出、错误只进 `errors`（ADR-004）；事件按
   (t_start, t_end) 排序返回（全局时间有序，Saleae 不变量）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `mdc` | 第 1 通道 | MDC 时钟通道名 |
| `mdio` | 第 2 通道 | MDIO 数据通道名 |
| `min_preamble_bits` | `1` | ST 首位 0 之前至少 N 个连续 1 才认帧头；0 = 容忍无 preamble |
| `clause` | `auto` | 帧格式 c22/c45/auto；auto 按 ST 位区分，强制时另一种 ST 记 st 错误 |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `mdio.transfer` | `clause / op / phyad / regad / prtad / devad / data / preamble_len / ta` | 每完整帧一个（CL45 address 帧与数据帧各自成事件）；地址字段按 clause 二选一（其余 None）；`ta` = 主机驱动帧采到的两位（规范 "10"）/ 读类帧 "z" |
| `mdio.warn` | — | ST/OP 不合法、帧头截断（错误码进 `errors`，label 带原采到位型） |

错误码表：`st`（强制 clause 下 ST 位型不合法）、`op`（CL22 OP 不合法）、
`ta`（主机驱动 TA ≠ 10，数值照常解出）、`truncated`（采集尾半帧）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`mdio.transfer`→`MDIO`、`mdio.warn`→`MDIO!`；内容列 = label
  （如 `R PHY 03 REG 1F = 0x55AA`、`ADDR PRT 03 DEV 1F = 0x0007`）。
- CSV 专有列（全并集 `mdio_` 前缀）：`mdio_op`、`mdio_phyad`、`mdio_regad`、
  `mdio_prtad`、`mdio_devad`、`mdio_data`、`mdio_ta`、`mdio_preamble`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `mdio.transfer`。无 payload 提取（数据字为设备相关的寄存器原始值，
  i3c/avsbus 先例）。
