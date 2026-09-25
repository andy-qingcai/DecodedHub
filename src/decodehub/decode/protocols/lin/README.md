# LIN 协议模块（`decode.py` / `encode.py`）

> LIN 2.x/1.x（Local Interconnect Network，ISO 17987 / LIN 1.3 / SAE J2602）
> 汽车单线低成本串行总线。物理层即 UART 8N1 位流。解码吃**数字跳变流**
> （DigitalWave），编码产出同一表示——两者构成往返测试对
> （`tests/property/test_lin_roundtrip.py`）。

## 信号模型

显性(dominant)=0、隐性(recessive)=1；空闲与帧间为隐性。字节格式与 UART 8N1
相同：起始位(0) + 8 数据位（LSB 先行）+ 停止位(1)，无奇偶位。帧结构：

1. **break**：显性 ≥13 位（规范），接收端放宽——判 break 的最短显性位数做
   参数 `break_bits`（默认 11；下限 10：数据字节 0x00 的最长显性游程为 9 位，
   阈值 ≥10 保证数据字节永不与 break 混淆）；
2. **break delimiter**：≥1 位隐性；
3. **sync 字节 0x55**（0b01010101）：波特率识别/校验点；
4. **PID 字节**：6 位帧 ID（低 6 位）+ 奇偶位 P0 = ID0⊕ID1⊕ID2⊕ID4（bit6）、
   P1 = ~(ID1⊕ID3⊕ID4⊕ID5)（bit7）；
5. **data 1–8 字节**：帧内长度由上层约定（不在帧内编码），解码照实记录实际
   收到的字节数；
6. **checksum**：256 反码和（累加逐字节、进位回卷、取 8 位反码）。
   classic = 仅累加 data；enhanced = 从 PID 字节起累加；`auto` 按帧 ID 解析：
   ID 0x3C–0x3F 诊断帧恒 classic，其余 enhanced（LIN 2.x 规则）。

## 编码器（encode.py）

语义帧（帧 ID + data）→ UART 8N1 位流展开（break + delimiter + sync + PID +
data + checksum）→ 仅记录**变化沿** → `DigitalWave.from_segments` 压缩为跳变
表。单帧入口 `encode_lin(pid, data, ...)`；多帧序列 `encode_lin_frames`
（帧间 = `idle_bits` 位隐性空闲）。校验和按**发送的 PID 字节**计算（缺陷注入
时隔离）。扰动参数：

- `break_bits`：编码 break 长度（默认 13；缩到 < 解码阈值即短 break 缺陷）；
- `parity_error`：翻转 PID 的 P0 位 → parity 错误帧；
- `checksum_error`：校验和字节取反 → checksum 错误帧；
- `sync_byte`（多帧入口）：改 sync 字节 → sync 错误头；
- `jitter_ui`（每沿 ±0.25×UI 均匀抖动，`maximum.accumulate` 保单调）、
  `drift_ppm`（恒定收发时钟比，解码端逐字节重锚吸收；CAN 同款模型）、
  `invert`（物理反相输出）。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样；每个字节以起始沿为锚做**锚定采样**（起始位
中点校验 + 位中点纯算术推进，≤10 位/字节的收发钟差 ≪ 半位，逐字节重锚即可）：

1. **break 扫描**：对每个显性候选沿测显性游程长度，`≥ break_bits×位时间` 判
   为新帧头（emit `lin.break` 细粒度事件，锚定 header 起点）；不足阈值跳过。
2. **头解析**：delimiter 位中点非隐性 → `framing`（继续解码）；下一显性沿锚定
   采样 sync 字节，非 0x55 → `lin.warn`（`sync`）并回到 break 扫描；PID 采样
   后核对 P0/P1，不符 → `parity`（ID 照常解出）；采样点越过采集视界 →
   `truncated`。
3. **data + checksum**：被动帧长未知——PID 后逐字节接收，最后一个字节即
   checksum、其余为 data；响应字节须在前一字节帧结束后 14 位内开始，否则按
   帧尾处理（LIN 2.x 响应空间 ≤1.4 字节）；至多 9 字节封顶（8 data +
   checksum）；下一候选沿的显性游程 ≥break 阈值时同样按帧尾处理（新帧头优先，
   数据字节最长游程 9 位 < 阈值，天然无歧义）；收满前候选沿耗尽/末字节截断 →
   `truncated`（checksum 置未完成）。校验和按帧 ID 解析的模式核对，不符 →
   `checksum`（数值照常解出）。
4. **错误恢复**：任何坏帧后，重同步点 = 下一段 ≥break_bits 的显性电平（新帧
   头 break）；帧间空闲期的短显性毛刺因游程不足阈值被静默跳过。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `lin` | 第 1 通道 | LIN 位流通道名 |
| `baud` | `19200` | 位速率 Hz（以 sync 字节 0x55 为校验点） |
| `checksum` | `auto` | 校验和模式 classic/enhanced/auto（auto：ID 0x3C–0x3F 诊断帧 classic、其余 enhanced） |
| `break_bits` | `11` | break 判定的显性最短位数（规范 13，接收端放宽；范围 10–26） |
| `invert` | `False` | 电平取反（探头高电平=显性时勾选） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `lin.frame` | `pid / id / parity_ok / data / checksum / checksum_ok / enhanced` | 每帧一个；`t_start` = break 起点，`t_end` = 末字节帧尾；`checksum` 未收到时为 -1；`enhanced` 为本帧实际校验模式 |
| `lin.break` | — | 帧头 break（细粒度标注，`t_start`/`t_end` = 显性游程；i2c 双轨先例） |
| `lin.warn` | — | 坏帧作废（sync 非 0x55 / 头截断 / 伪起始，帧 ID 未解出） |

错误码表：`parity`（PID 奇偶位不符，ID 照常解出）、`checksum`（校验和不符，
数值照常解出）、`sync`（sync 字节非 0x55，头作废）、`framing`（delimiter /
停止位中点非隐性）、`truncated`（采集尾截断或 data/checksum 段不完整）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`lin.frame`→`LIN`、`lin.break`→`LIN-BRK`、`lin.warn`→`LIN!`；
  内容列 = label（如 `0x1A [2] 01 02`）。
- CSV 专有列（`lin_` 前缀保证并集唯一）：`lin_id`、`lin_pid`、`lin_parity`
  （OK/ERR）、`lin_data`（hex）、`lin_enhanced`（enhanced/classic）。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `lin.frame`。payload 提取：`data` → bytes（ADR-016，与 can 同构）。
