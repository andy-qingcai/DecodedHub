# I2S 协议模块（`decode.py` / `encode.py`）

> I2S 数字音频三线同步总线被动解码（Philips/NXP 标准 I2S；左对齐 LJ、
> 右对齐 RJ 器件变体）。输入 SCK/WS/SD 三条数字通道，解码吃数字跳变流
> （DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_i2s_roundtrip.py`，矩阵 IS1–IS8 见
> docs/60-testing.md）。

## 信号模型

三线同步（SPI 先例的时钟采样惯例）：SCK/BCLK 连续位时钟、WS/LRCLK 字选择、
SD 串行数据。**接收机在 SCK 上升沿采样**；WS 于 SCK 下降沿翻转；槽 =
两次 WS 翻转之间的位周期，槽宽 = 槽内上升沿数。WS 电平标识声道：0=左、
1=右（部分 LJ/RJ 器件反相，`ws_low_left` 参数化）。数据 MSB 先行，无填充、
无校验、无帧界。

对齐格式（`format`）：

- `i2s`（Philips 标准）：WS 翻转**领先 MSB 一个时钟**——槽内第 1 拍为延迟
  位（时序上属上一词 LSB 位置，无信息），数据取第 2 拍起 `word_bits` 位；
- `lj`（左对齐）：无延迟，MSB 对 WS 沿，自首拍取 `word_bits` 位；
- `rj`（右对齐）：LSB 对槽末，取槽尾 `word_bits` 位。

槽宽大于词宽时槽尾为填充拍（驱动 0，不携带信息）。

## 编码器（encode.py）

采样值序列（偶数位=左声道、奇数位=右声道）→ 逐槽位流 → 三通道 NRZ
快照（仅记录变化沿）→ `DigitalWave.from_segments`。WS 与 SD 均于 SCK
下降沿切换（WS 沿领先槽首上升沿半周期），SD 于上升沿被采样；标准格式
延迟位与槽尾填充驱动 0；起始 WS 电平取首槽反相，保证首槽 WS 沿真实存在。
契约：`i2s` 要求 `slot_bits ≥ word_bits+1`（WS 领先 MSB 一拍）；`lj`/`rj`
要求 `slot_bits ≥ word_bits`；采样值须落在词宽内。

## 解码器（decode.py）

ADR-005 跳变驱动，不重采样：

1. **采样沿**：SCK 上升沿序列 = 采样时刻（I2S 接收机约定）；
2. **槽划分**：WS 翻转点为槽界；槽内采样 SD 电平，槽宽按实际沿数记；
   空槽（WS 翻转间无 SCK 沿）= 时钟停振 → `sck-stall` 告警；
3. **对齐提取**：按 `format` 从槽内采样序列取数据位（i2s 跳过首拍延迟位），
   MSB 先行拼值；显式 `word_bits` 超槽可用位 → `form` 标注、按可用位
   MSB 对齐解出（数值照常解出，ADR-004）；
4. 采集尾的不完整槽按实际沿数照常解出（音频流截断为常态，不标错误）。

已知边界：标准格式 16/16（词宽=槽宽）配置的 LSB 落在下一槽延迟位，本实现
不跨槽拼接——显式 word_bits 时按 form 标注、自动 word_bits 时 LSB 截去
（用 `slot_bits ≥ word_bits+1` 的槽宽即无此问题，如 16 词/32 槽）；WS 抖动
（槽内毛刺翻转）会切成短槽并按实际位宽解出；采集**首槽**被触发点截短时
按剩余沿数解出短词（与尾槽截断同口径，不标注）；sck-stall 只对起振后的
空槽告警——采集起始时钟尚未出现不算停振。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `sck` | 第 1 通道 | 位时钟 SCK/BCLK 通道名 |
| `ws` | 第 2 通道 | 字选择 WS/LRCLK 通道名 |
| `sd` | 第 3 通道 | 串行数据 SD 通道名 |
| `format` | `i2s` | 对齐格式：`i2s`/`lj`/`rj` |
| `word_bits` | `0` | 数据位宽（0 = 自动：i2s 取槽宽-1，lj/rj 取全槽） |
| `ws_low_left` | `True` | WS 低电平 = 左声道（部分 LJ/RJ 器件反相时取消） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `i2s.word` | `left / value / word_bits / slot_bits` | 每声道槽一个；`left`=True 左声道；`value` MSB 先行解出 |
| `i2s.warn` | — | 空槽（SCK 停振） |

错误码表：`form`（词宽超槽，可用位 MSB 对齐照常解出）、`sck-stall`
（槽内无 SCK 沿）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`i2s.word`→`I2S·词`、`i2s.warn`→`I2S!`；内容列 = label
  （如 `L:0x1234`、`R:0x5678`）。
- CSV 专有列：`channel`（L/R）、`value`、`word_bits`、`slot_bits`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `i2s.word`。无 payload.py：音频采样值非自然字节流（avsbus 先例）。
