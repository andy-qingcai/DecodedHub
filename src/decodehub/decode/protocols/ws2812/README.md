# WS2812 协议模块（`decode.py` / `encode.py`）

> WS2812/SK6812 族单线 LED 链被动解码（含 WS2811 400kHz 低速档时序）。
> 单线 DIN、NRZ 脉宽编码：解码吃**数字跳变流**（DigitalWave），编码产出同一
> 表示——构成往返测试对（`tests/property/test_ws2812_roundtrip.py`，矩阵
> WS1–WS10 见 docs/60-testing.md）。

## 信号模型

单线 DIN，空闲低电平。每一位 = **先高后低的脉冲**，位值只由**高脉冲宽度**决定：
0 位高 T0H（800kHz 族 ≈0.35µs）、1 位高 T1H（≈0.7µs，Datasheet 容差 ±150ns），
随后低电平填充至位周期（≈1.25µs）；WS2811 400kHz 低速档约 T0H=1.25µs /
T1H=2.5µs（全部参数化）。数据 **MSB 先行**，字节序 GRB（WS2812/WS2812B 缺省）
或 RGB；SK6812 为 GRBW 32 位（`bits_per_pixel=32`，第 4 字节为白分量 W）。
帧分隔 = **复位/锁存**：≥50µs（`reset_s`）连续低电平，分隔链上各帧并标记链尾；
复位后像素序号归零、重新开始下一链。线无应答、无校验——信号完整性全靠时序。

## 编码器（encode.py）

逐像素按 `order` 重排字节（grb: G,R,B[,W]）、MSB 先行展开为位流，每位生成
高脉冲 + 低填充段，**仅记录变化沿**（`(t, 新电平)`）→ `DigitalWave.from_segments`
压缩为跳变表。链尾 `reset=True` 追加 60µs 锁存低电平（规格下限 50µs + 20% 裕量）。
扰动参数：`jitter_s` 把全部下降沿确定性延迟（无随机数，ADR-002）——高脉冲
随之展宽，推入判决死区即得 `ambiguous_bit` 错误样本。契约错误（非法
order/位宽、颜色分量越界、`t_low ≤ max(T0H,T1H)`、jitter 越过下一位上升沿）
一律 `ValueError` fail fast。前导低电平一个位周期，保证首沿为真实上升沿。

## 解码器（decode.py）

ADR-005 跳变驱动，不重采样：

1. **位判决**：每个上升沿—下降沿对的高宽度 `w` 对照判决阈值
   `threshold_s`（缺省 (T0H+T1H)/2 ≈ 0.525µs）：`w ≥ 阈值` → 1，否则 0；
   `|w − 阈值| ≤ dead_zone_s`（缺省 (T1H−T0H)/4 ≈ 87.5ns）→ `ambiguous_bit`
   错误字段，**数值仍按阈值照常解出**（ADR-004）；
2. **像素组装**：位流按 `bits_per_pixel`（24/32）分组、MSB 先行拼 `value`，
   按 `order` 拆出 r/g/b（与 w）；凑满一组即出 `ws2812.pixel` 事件；
3. **复位/锁存**：下降沿与下一上升沿之间（或链尾至采集末）连续低电平
   ≥ `reset_s` → `ws2812.reset` 事件、链内像素序号归零——错误不中断，
   复位即恢复点，重新开始下一链；
4. **截断**：复位前（或采集尾）剩余不足一个像素位组 → 该组照常解出、标
   `truncated`（缺失低位字节补 0，`value` 保留已收部分值）；采集中止在
   高电平按冻结外推（shared/waves）计最后一位。

已知边界：采集起始的悬挂高电平无上升沿可配对、宽度不可知，静默忽略
（与 sdio 中段起采同口径）；判决死区只对**高宽度**生效，低电平宽度不参与
判位（位周期由发端保证）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `din` | 第 1 通道 | 数据 DIN 通道名 |
| `t0h_s` | `0.35e-6` | 0 位高脉冲宽度 s（400kHz 族 ≈1.25µs） |
| `t1h_s` | `0.7e-6` | 1 位高脉冲宽度 s（400kHz 族 ≈2.5µs） |
| `threshold_s` | `None` | 0/1 判决阈值 s；None = (T0H+T1H)/2 |
| `dead_zone_s` | `None` | 判决死区半宽 s；None = (T1H−T0H)/4 |
| `reset_s` | `50e-6` | 复位/锁存低电平时长下限 s |
| `order` | `grb` | 线上字节序：`grb`/`rgb` |
| `bits_per_pixel` | `24` | 像素位宽 24（RGB）/ 32（RGBW，SK6812） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `ws2812.pixel` | `index / r / g / b / w / bits / value` | 每像素一个；`index` 链内序号；`w` 仅 32 位（24 位为 None）；`value` = 线上 MSB-first 拼值（截断组为部分值） |
| `ws2812.reset` | —（`index` 恒 0） | 复位/锁存标注，`t_start`/`t_end` = 低电平起止 |

错误码表：`ambiguous_bit`（高宽度落在判决死区，数值照常解出）、
`truncated`（复位前/采集尾剩余不足一个像素位组，部分值照常解出）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`ws2812.pixel`→`WS2812·像素`、`ws2812.reset`→`WS2812·复位`；
  内容列 = label（如 `#0 AA5533`、截断组 `#2 00AA55·17b`）。
- CSV 专有列：`ws2812_index / ws2812_r / ws2812_g / ws2812_b / ws2812_w /
  ws2812_bits`（并集内独特，先到先得）。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `ws2812.pixel`。无 payload.py：像素颜色非自然字节流，`value` 随事件发布
  （i2s/avsbus 先例）。
