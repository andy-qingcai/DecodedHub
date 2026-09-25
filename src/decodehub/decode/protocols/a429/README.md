# A429（ARINC 429）协议模块（`decode.py` / `encode.py`）

> 航空电子 ARINC 429 总线被动解码：差分双极性 RZ 三态、32 位定长字、
> **无同步字、靠字间隔 gap 定界**、单源单向广播（点对点，收一对线即可）。
> 输入 a_pos/a_neg 两条数字通道，解码吃数字跳变流（DigitalWave），编码产出
> 同一表示——构成往返测试对（`tests/property/test_a429_roundtrip.py`）。

## 信号模型

物理层为差分双极性 RZ 三态，由 a_pos（A 线）/a_neg（B 线）两根数字线还原：

| 三态 | a_pos | a_neg | 含义 |
|---|---|---|---|
| HI | 1 | 0 | 位值 1 |
| LO | 0 | 1 | 位值 0 |
| NULL | 0 | 0 | 空闲 / 位后半 / 字间隔 |
| （非法） | 1 | 1 | 物理非法态（探头/接线错误）→ 告警 |

每位元 = **前半**（T/2）极性脉冲（1=HI / 0=LO）+ **后半**（T/2）恒 NULL。
推论：字内每一位都自带一颗脉冲——位流**自时钟**，脉冲即采样事件。
字 = 32 个连续位元；字与字之间以 ≥ `min_gap_bits` 位时间的 NULL 静默间隔
分隔（429 规范惯例缺省 4 位）。位速率两档：**100 kbps**（高速）与
**12.5 kbps**（低速）。

字位 1 先传；字段布局（线上位序）：

| 字段 | 字位 | 线上位序 | 说明 |
|---|---|---|---|
| label | 1–8 | **MSB 先行**（与其余字段相反） | 八进制呈现，如 `205o` |
| SDI | 9–10 | LSB 先行 | 源/目的标识 0–3 |
| data | 11–29 | LSB 先行 | 原始 19 位；`fmt` 参数只影响呈现注释 |
| SSM | 30–31 | LSB 先行 | 符号/状态矩阵 0–3 |
| P | 32 | — | 奇校验：全字 1 的个数为奇 |

label 的"高位先传"意味着：收集到的前 8 个线上位按传输序就是 label 的
MSB→LSB，解码端**反转拼值**后按八进制读数（`205o` = 0b10_000_101）。

## 编码器（encode.py）

`encode_a429(words, *, speed="100k", min_gap_bits=4, jitter_ui=0,
drift_ppm=0, parity_error_at=None, gap_jitter_bits=0, idle_bits=8,
seed=None) -> DigitalWave(APOS, ANEG)`：

- `words` 每项 `(label, sdi, data, ssm)`；label 接受 int 0–255 或八进制串
  （`"205"` / `"205o"`）；
- 逐字展开 32 位（`word_bits`：label MSB 先行 + 奇校验），每位两段
  （脉冲 T/2 → NULL T/2），仅记录**变化沿** → `DigitalWave.from_segments`
  压缩为双线位域跳变表（bit0=APOS、bit1=ANEG）；
- `speed`：`"100k"`/`"12.5k"` 或 Hz 数值；`min_gap_bits`：字间 NULL 位时间；
- 扰动：`jitter_ui`（每边 ±0.25×UI 均匀抖动、保单调）、`drift_ppm`（位周期
  按字序号递进缩放）、`parity_error_at`（字下标，翻转校验位 → parity 错）、
  `gap_jitter_bits`（字间隔 ±均匀抖动，可制造 < min_gap_bits 的超规范短间隔）、
  `idle_bits`（首字前导 NULL）。

## 解码器（decode.py）

ADR-005 跳变驱动，不重采样：

1. **三态还原**：两线跳变点合并推进 `(pos,neg)` 状态；进入 HI/LO 记一颗
   脉冲（起点 + 位值），回到 NULL 结束；`"11"` 双高记 `invalid-level`
   告警游程、按 NULL 对待，解码不中断；
2. **速率仲裁**（`speed="auto"`）：相邻脉冲间隔的最小值聚类
   （`T = median{w ≤ 1.5·min}`）——字间隔 ≥ min_gap_bits 不会污染最小簇；
   若 ≥3 个间隔聚在 8×T±3%（12.5k 连续位特征）→ `speed-mixed` 告警、
   按较快档解码。**假设声明**：单采集混两档时，"12.5k 连续位间隔"与
   "100k 的 7 位字间隔"数学不可分，混档流不能可靠分层解码——显式
   `speed` 只解对应档位，另一档位会退化为逐脉冲短字（truncated）；
3. **gap 定界字循环**：字首脉冲起字；下一脉冲间隔换算 `gap_bits =
   间隔/T − 1`：
   - `gap_bits ≥ min_gap_bits − 0.5`（半位容差）→ 字边界：收字（不足 32 位
     → `truncated`），该脉冲起下一字；
   - 字已满 32 位但间隔不足 → 字照常发出 + `gap_violation` 告警（超规范
     连续发送），下一字从该脉冲照常解出；
   - 字内 `间隔 ≈ n·T`（n>1，位元缺失）或偏离整数位栅格（>半位）→
     `gap_violation`，缺失位元按 0 补位继续收（诚实标注，ADR-004）；
4. **字段解析**：label 前 8 位反转拼值（八进制）、SDI/data/SSM 按 LSB 先行
   拼值、奇校验（不符 → `parity`；truncated 字校验未完成 → `parity_ok=False`，
   can.crc_ok 先例）。`fmt=bnr/bcd/raw` 只改变事件 label 的呈现注释
   （19 位补码 ±幅值 / 4 位一组 / 十六进制），不改 `data` 数值。

恢复点：字级 = 下一个字边界（gap ≥ min_gap_bits）；总线级 = 线对回到合法
三态。采集首字中段起采按剩余位收字（truncated，JT7 同口径诚实降级）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `apos` | 第 1 通道 | A 线通道名（同相 = 位值 1） |
| `aneg` | 第 2 通道 | B 线通道名（反相 = 位值 0） |
| `speed` | `auto` | 位速率：`auto`（脉冲间隔聚类仲裁，混两档告警）/`100k`/`12.5k` |
| `min_gap_bits` | `4` | 字定界 gap 阈值（位时间） |
| `fmt` | `bnr` | data 呈现注释：`bnr`/`bcd`/`raw`（不改数值） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `a429.word` | `label_id / sdi / data / ssm / parity_ok` | 每个 32 位字一个；`label_id` 八进制呈现（`205o`），`data` 原始 19 位 |
| `a429.warn` | — | 总线级异常（不归属单个字）：速率混杂、字间隔不足、线对双高 |

错误码表：

| 错误码 | 语义 |
|---|---|
| `parity` | 32 位收齐但全字 1 的个数为偶（奇校验失败）；数值照常解出 |
| `truncated` | 不足 32 位遇字边界/采集尾；`parity_ok=False`（校验未完成） |
| `gap_violation` | 字内位元缺失/偏离位栅格（按 0 补位继续）或字间隔 < min_gap_bits（超规范连续发送） |
| `speed-mixed` | auto 仲裁检测到两档速率活动（按较快档解码，慢速档误判为字边界） |
| `invalid-level` | 线对双高（非法电平态），按 NULL 对待 |

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`a429.word`→`A429·字`、`a429.warn`→`A429!`；内容列 = label
  （如 `205o SDI=0 SSM=00 D=0x1FFFE (BNR +131070)`）。
- CSV 专有列：`label_oct`（八进制）、`sdi`、`data19`（十六进制）、`ssm`、
  `par`（OK/ERR）——列名在全协议并集内独特。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `a429.word`。无 payload.py：字段按字语义呈现，无自然字节流载荷
  （i3c/avsbus 先例）。
