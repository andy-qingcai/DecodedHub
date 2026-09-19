# JTAG 协议模块（`decode.py` / `encode.py`）

> IEEE Std 1149.1 Test Access Port（TAP）被动解码：16 状态 TAP 状态机跟踪 +
> 指令/数据寄存器移位扫描。规范依据：TI《IEEE Std 1149.1 (JTAG) Testability
> Primer》Figure 3-3 / §3（TAP 状态图与采样规则的标准转述）。
> 解码吃数字跳变流（DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_jtag_roundtrip.py` 矩阵 JT10–JT12；单元矩阵 JT1–JT9
> 见 `tests/unit/test_jtag_decoder.py`，docs/60-testing.md）。

## 信号模型

四线：**TCK**（host 驱动时钟）、**TMS**（模式选择）、**TDI**（host→target
数据）、**TDO**（target→host 数据，可选解码）。TMS/TDI 在 TCK **上升沿**采样；
TDO 在**下降沿**变化、同一上升沿被采样——解码统一在上升沿读全部信号
（spec 固定，无 sample_edge 参数，与 swd 不同）。

16 状态 TAP 状态机（`_TAP` 表逐边对齐 Figure 3-3）：Test-Logic-Reset（TLR）
为唯一稳态，**TMS 连续 5 个 TCK 高电平从任意状态进入**；TMS=0 从 TLR 回
Run-Test/Idle（RTI）。扫描路径：Select-DR/IR → Capture（末沿并行装载）→
Shift（逐位）→ Exit1 → [Pause ⇄ Exit2 可暂停续移] → Update。

- 移位时序：装载发生在 Capture 期末沿（进入 Shift 的那个上升沿）；此后每
  个 Shift 期末沿移 1 位（含 TMS=1 的退出沿）——n 位扫描 = 恰好 n 个 Shift 期。
- 线序惯例：**线上首 bit = 值的 LSB**（SVF/UrJTAG 惯例）；事件同时保留
  `tdi_bits/tdo_bits` 原始线序，数值字段 `tdi/tdo` 按此惯例组装。
- TDO 在 Shift 之外释放（线上拉读高）：只要配置了 TDO 通道就照实采集。

## 编码器（encode.py）

TAP 操作序列（reset / idle / scan）→ TCK/TMS/TDI(/TDO) 波形。每时钟 =
下降沿驱动 + 半周期后上升沿。`reset` 为 5 拍 TMS=1 + 1 拍 TMS=0（落回 RTI，
保证后续扫描起点确定）；`scan` 从 RTI 出发走 Select→Capture→Shift→Exit1→
Update，`pause_after` 在该位后插入 Pause 暂停再续移（合并为一次扫描）。
TDO 通道只在任一 op 携带 `tdo` 时输出，未指明处线上拉读高。JTAG 无校验位，
错误样本（截断/中途起采）由测试直接裁剪波形构造。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：取 TCK 上升沿采样点，逐点读 TMS/TDI(/TDO)，
按 `_TAP` 表走 16 状态机：

1. **扫描采集**：进入 Capture 开缓冲；pre-state 为 Shift 的每个采样沿收
   1 位 TDI（TDO 同沿采集）；进入 Update 发 `jtag.ir_scan` / `jtag.dr_scan`
   （span = Capture 入沿 → Update 入沿）。Pause→Exit2→Shift 续移并入同一
   缓冲——一次暂停分割的扫描合并为一个事件。零位移扫描（Capture→Exit1）
   照常成事件（length=0）。
2. **复位**：进入 TLR（含 Select-IR 的 TMS=1 路径）发 `jtag.reset`（每次
   进入一次，TLR 自环不重复）；复位打断的开放扫描静默丢弃（swd reset 先例）。
3. **截断**：采集结束时扫描仍开放 → `jtag.warn` truncated（已收位数入
   label，ADR-004）。
4. **初始状态假设 RTI**（已知边界）：采集自扫描中段开始时首个扫描可能误
   归属；TMS=1 连续 5 拍使解码状态从任意情况收敛到 TLR，复位后与真实状态
   严格同步（JT7 钉死该行为）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `clk` | 第 1 通道 | TCK 通道名 |
| `tms` | 第 2 通道 | TMS 通道名 |
| `tdi` | 第 3 通道 | TDI 通道名 |
| `tdo` | 第 4 通道（无则不解码） | TDO 通道名 |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `jtag.ir_scan` / `jtag.dr_scan` | `reg / length / tdi / tdo / tdi_bits / tdo_bits` | 每次移位扫描一个（Pause 合并）；`tdo/tdo_bits` 仅在 TDO 通道存在时非空 |
| `jtag.reset` | — | 进入 Test-Logic-Reset（每次进入一次） |
| `jtag.warn` | — | 扫描截断（采集尾） |

错误码表：`truncated`（采集尾残扫描）——核心词表既有码，无需 register。
JTAG 无校验位，不存在 crc/parity 类错误。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`jtag.ir_scan`→`JTAG·IR`、`jtag.dr_scan`→`JTAG·DR`、
  `jtag.reset`→`JTAG·复位`、`jtag.warn`→`JTAG!`；内容列 = label
  （如 `IR[8] TDI=0xE1 TDO=0x89`）。
- CSV 专有列：`jtag_reg`、`shift_len`、`tdi_val`、`tdo_val`、`tdi_bits`、
  `tdo_bits`（并集内独特，jtag 按字典序位于 i3c 与 spi 之间）。
- 时序图 span：参与；run_decode 摘要 preview：`jtag.reset`、`jtag.ir_scan`、
  `jtag.dr_scan`。无 payload 提取（扫描寄存器语义设备相关，swd/sdio 先例）。
