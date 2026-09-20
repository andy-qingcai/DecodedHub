# SDIO 协议模块（`decode.py` / `encode.py`）

> SD/SDIO 总线**命令线**被动解码（SD Part 1 Physical Layer Simplified Spec
> v9.10 §4.5/§4.7/§4.9；SDIO Part E1 Simplified Spec v3.00 §3.3/§5）。
> 解码吃数字跳变流（DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_sdio_roundtrip.py`，矩阵 SD10–SD12 见 docs/60-testing.md；
> 单元矩阵 SD1–SD9 见 `tests/unit/test_sdio_decoder.py`）。

## 信号模型

三线总线：**SDCLK**（host 驱动时钟）+ **SDCMD**（双向命令线，空闲被拉高）+
DAT0-3（数据）。本模块只解码命令线；发送方在时钟**下降沿**驱动 CMD，接收方在
**上升沿**采样（`sample_edge` 可反选）。

命令（host→card）与大多数响应（card→host）为 48 位，MSB 先行：

| 段 | 位 | 命令 | 响应 R1/R5/R6/R7 | 响应 R3/R4 | 响应 R2（136 位） |
|---|---|---|---|---|---|
| start | 47 / 135 | 0 | 0 | 0 | 0 |
| tx | 46 / 134 | 1（host） | 0（card） | 0 | 0 |
| index | [45:40] | 命令号 | 回显命令号 | 保留 `111111` | 保留 `111111` |
| 内容 | [39:8] / R2:[127:8] | 参数 32 位 | 状态/参数 32 位 | OCR 等 32 位 | CID/CSD 内容 120 位 |
| CRC7 | [7:1] | CRC7 | CRC7 | 保留 `111111`（无 CRC） | 内部 CRC7（保护 120 位） |
| end | 0 | 1 | 1 | 1 | 1 |

- CRC7：G(x)=x⁷+x³+1，MSB 先行，M(x)·x⁷ 除 G(x) 余数；命令/48 位响应保护
  40 位（位 [47:8]），R2 内部 CRC 保护 120 位（位 [127:8]）。规范 §4.5 三条
  示例位串是测试锚（SD1，独立于 encode.py）。
- 帧间 CMD 释放为高：命令→响应 ≥NCR（2..8 时钟），响应→命令 ≥NCC（8 时钟）。
- R1b 与 R1 在命令线上同形（busy 走 DAT0）；R3/R4 线上形态相同（索引与 CRC
  位均为保留 `111111`），只能靠前导命令区分（ACMD41→R3、CMD5→R4）。

**已知边界**：DAT0-3 上的数据块（CRC16、宽总线、busy）不在本模块范围；
响应先于任何命令出现（采集自响应对中段开始）时无法定长，见解码器 §重锁。

## 编码器（encode.py）

语义帧列表 → SDCLK+SDCMD 波形。每时钟 = 下降沿驱动本位 + 半周期后上升沿；
帧间发 `ncr_clocks` 个高电平时钟（默认 4，spec 2..8）。帧直接按帧坐标搭建
（48 位命令/响应；136 位 R2 的 payload 由内部 CRC7 保护）。扰动参数：
`crc_error` 翻转对应帧 CRC 位即得错误样本；`drift_ppm` 给 SDCLK 注入逐半周期
相对钟漂（采样沿真实跟随 CLK 边沿，天然吸收）；`{"idle": n}` 插入额外空闲。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：取 SDCLK 采样沿（缺省上升沿）得到采样点序列，
逐点 `level_at` 读 CMD，得到位流后跑**锚定 + 滑窗**扫描：

1. **锚定**：每个"1→0"跳变都是候选帧首（真实帧首必为空闲高后的起始位 0）；
   候选窗第 2 位（tx）定方向：1 = 命令（48 位），0 = 响应（48 位；前导命令为
   CMD2/9/10 时 136 位）。
2. **帧校验**：end bit=1 才收帧；CRC7 按类型校验（命令/48 位响应 40 位、
   R2 内部 120 位；R3/R4 的 [7:1] 是保留位，`crc_ok=None` 不校验）。校验失败
   **数值照常解出**（ADR-004），错误进 `errors` 字段，解码不中断。
3. **应答分类**（上下文 = 前导 host 命令）：CMD2/9/10→R2、CMD3→R6、CMD5→R4、
   CMD8→R7、CMD41(ACMD41)→R3、CMD52/53→R5、其余→R1。无上下文（采集自响应
   中段开始）按形态降级：索引 63→r3、否则 r1。
4. **失锁重锁（滑窗）**：end bit≠1 = 失锁（帧中段起采/坏帧级联）——报一次
   `framing` 告警，随后逐位滑动候选窗，重锁要求 end=1 且 CRC 成立（R3/R4 按
   保留位形态），避免把帧体内偶然 1→0 锁成伪帧。这是被动解码对"帧间只有
   2..8 时钟高电平、无独特同步字"的务实解法；损坏的时钟计数仍可能级联错位，
   属被动解码固有限制（swd 先例）。
5. **截断**：采集结束仍有残窗/半帧 → `truncated` 告警（失锁期间不再重复报）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `clk` | 第 1 通道 | SDCLK 通道名 |
| `cmd` | 第 2 通道 | SDCMD 通道名 |
| `sample_edge` | `rising` | CMD 采样时钟沿（rising / falling） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `sdio.command` | `index / arg / crc_ok` | 每命令帧一个；label 含常见命令助记（CMD52 IO_RW_DIRECT 等） |
| `sdio.response` | `index / arg / rtype / rca / flags / payload / crc_ok` | `rtype` = r1/r2/r3/r4/r5/r6/r7；`rca` 仅 R6（arg[31:16]）；`flags` 仅 R5（arg[15:8] 标志字节）；`payload` 仅 R2（120 位 CID/CSD 内容）；`crc_ok=None` = R3/R4 无 CRC |
| `sdio.warn` | — | framing（end bit≠0 帧型）/ truncated（采集尾残窗） |

错误码表：`crc`（CRC7 不符，数值照常解出）、`framing`（end bit≠1，失锁滑窗
重锁）、`truncated`（采集尾截断）——均为核心词表既有码，无需 register。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`sdio.command`→`SDIO命令`、`sdio.response`→`SDIO响应`、
  `sdio.warn`→`SDIO!`；内容列 = label（如 `CMD52 IO_RW_DIRECT = 0x87F80000`、
  `R6 RCA=0x1234 status=0x0900`）。
- CSV 专有列：`cmd_index`、`argument`、`resp_type`、`rca`、`flags`、`crc_ok`、
  `payload_hex`（并集内独特，sdio 按字典序位于 i3c 与 spi 之间）。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `sdio.command`、`sdio.response`。无 payload 提取（命令线无数据载荷语义，
  arg 字段即语义载体，i3c/avsbus 先例）。
