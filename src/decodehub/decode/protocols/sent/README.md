# SENT 协议模块（`decode.py` / `encode.py`）

> SAE J2716 SENT（Single Edge Nibble Transmission，单边沿 nibble 传输）快通道
> 被动解码。单线汽车传感器接口：下拉开漏、空闲高电平、**边沿间隔编码**。
> 解码吃数字跳变流（DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_sent_roundtrip.py`，矩阵 SE1–SE10 见 docs/60-testing.md）。

## 信号模型

空闲高电平；每个 nibble 由**相邻两次下降沿的间隔**定义（tick 周期 Ttick，
典型 3µs）。下降沿本身是 ≈1 tick 宽的低脉冲，nibble 之间为高电平——间隔
测量以低脉冲起点（下降沿）为锚，与脉冲宽度细节解耦：

| 间隔（tick） | 含义 |
|---|---|
| 56 | sync/calibration pulse（帧头） |
| 12 + value（value 0–15 → 12–27） | status / 数据 / CRC nibble |
| ≥ 300 | pause pulse（帧尾，可选） |

帧结构：**sync(56) → status nibble → 6 个 data nibble（24 bit，MSB nibble
first）→ CRC-4 nibble → 可选 pause**。帧间可背靠背（无 pause 时下一帧的
sync 紧随 CRC nibble 间隔之后）。

**CRC-4（SAE J2716）逐步算法**：

1. CRC 寄存器初始化为 `0101`；
2. 对 status、d0…d5 共 7 个 nibble 依次处理（每 nibble **MSB 位先行**，逐位）：
   ① 位入 LSB 后整寄存器左移一位（`crc = (crc << 1) | bit`，4 bit 截断）；
   ② 若**移位前**的 MSB（bit3）为 1，则 `crc ^= 1101`（多项式
   x⁴+x³+x²+1 的约简形式）；
3. 全部位处理完后**最终取反**：`crc = ~crc & 0xF`；
4. 取反结果即线上 CRC nibble 值。

等价的查表形式（本实现所用，逐 nibble 一步）：`crc = SHIFT4[crc] ^ nibble`，
其中 `SHIFT4 = (0,13,7,10,14,3,9,4,1,12,6,11,15,2,8,5)` 为初值 0 的 LFSR 连移
4 拍（与 J2716 官方 256 项大表 Input=0 列一致，Allegro AN296177 SENT4
SML-TABLE 同源）。注意业界存在不取反/不含 status 的变体（部分厂商以
「6 数据 nibble + 追加零 nibble」实现，见 Allegro AN296177）；本实现按标准
文字：**含 status、初值 0101、最终取反**。

## 编码器（encode.py）

`encode_sent(status, data24, *, tick_s=3e-6, pause=False, jitter_ticks=0.0,
drift_ppm=0.0, crc_error=False, interval_error=False, idle_ticks=8.0,
seed=None)`：帧展开为 tick 边界序列 → 每边界 1 tick 低脉冲 → **只记变化沿**
经 `DigitalWave.from_segments` 压缩。`encode_sent_frames(frames, …)` 接受
`(status, data24)` 二元组或 dict（`pause`/`crc_error`/`interval_error` 可逐帧
覆盖）合成多帧序列。扰动参数：`crc_error` 翻转 CRC nibble 最低位；
`interval_error` 把第 3 个数据 nibble 的间隔改为 30 tick（12–27 档外又非
sync/pause → invalid_nibble）；`jitter_ticks` 每条沿 ±jitter·Ttick 均匀抖动
（`maximum.accumulate` 保单调）；`drift_ppm` 按帧序号累积缩放 tick 周期
（发端钟差）。pause pulse 编码周期取 320 tick（规格仅设 ≥300 下限）。

## 解码器（decode.py）

跳变驱动（ADR-005），只消费下降沿序列，不重采样：

1. **sync 狩猎**：间隔 ∈ 56·Ttick·(1±tolerance) 即帧头候选；帧内 tick 周期
   以 sync 间隔**实测值校准**（T_use = w_sync/56）——发端钟差被逐帧吸收，
   `tick_s` 参数只用于狩猎窗口。
2. **nibble 量化**：值 = `round(间隔/T_use) − 12`（12–27 档外 → 无效）；相邻
   tick 档的 ±tolerance 容差带互相重叠，故按最近 tick 数量化，再以
   ±tolerance 门限拒绝远离任何整数档的间隔（30 tick 垃圾、pause 等）。
3. **帧判定**：8 个 nibble 齐后组装 status/data24/CRC，CRC-4 校验（不符只标
   `crc` 字段，数值照常解出）；CRC 后间隔 ≥ 300·T_use·(1−tol) 判 pause 在；
   采集尾以 `t_end` 为视界——不足 300 tick 即无法证实 pause，
   `require_pause=True` 时保守标注 `no_pause`（README 与测试钉死该语义）。
4. **错误恢复点**：帧中出现无效间隔（12–27/56/300 三档都不匹配）→ 当前帧
   作废（`sent.warn`，`invalid_nibble`），回到「等待下一个 56 tick sync」重
   新同步；**该无效间隔本身若恰为 56 tick（如数据段中混入 sync 周期脉冲），
   当帧即作为下一帧 sync 恢复**，不丢帧。采集尾帧不完整 → `sent.warn`
   （`truncated`），已解出的 nibble 照常发 `sent.nibble` 供标注。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `sent` | 第 1 通道 | SENT 信号通道名 |
| `tick_s` | `3e-6` | tick 周期秒（典型 3µs；仅用于 sync 狩猎窗口） |
| `tolerance` | `0.2` | 间隔相对容差（±20% 典型；上限 0.34 保证 sync/nibble/pause 三档窗口不重叠） |
| `require_pause` | `False` | 要求帧尾 pause pulse（缺失 → `no_pause` 错误字段） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `sent.frame` | `status / data / crc / crc_ok / pause` | 每完整帧一个；`data` 为 24 bit（MSB nibble first）；`t_start` = sync 下降沿，`t_end` = CRC 间隔终点 |
| `sent.nibble` | `index / value / ticks` | 细粒度（时序图标注）；`index` 0=status、1–6=data、7=CRC；`ticks` 为实测间隔（T_use 归一）；帧作废时已解出的 nibble 照常发出 |
| `sent.warn` | — | 帧作废（无效间隔）与采集尾截断（帧不完整） |

错误码表：`invalid_nibble`（sent.warn，间隔不属于 12–27/56/300 任何一档，
帧作废并重同步）、`crc`（sent.frame，CRC-4 不符，数值照常解出）、
`no_pause`（sent.frame，`require_pause=True` 时帧尾无 pause / 采集尾无法
证实）、`truncated`（sent.warn，sync 后不足 8 个 nibble 采集即结束）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`sent.frame`→`SENT`、`sent.nibble`→`SENT·N`、`sent.warn`→
  `SENT!`；内容列 = label（如 `S3 0x1B2C3D CRC OK`、`n4=0xA`）。
- CSV 专有列：`sent_status`、`sent_data24`、`sent_crc`、`sent_crc_ok`
  （OK/BAD）、`sent_pause`（P）、`sent_nib`、`sent_ticks`（帧级 5 列 +
  nibble 2 列，均 `sent_` 前缀，全协议并集内独特）。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `sent.frame`。payload 提取：24 bit 数据 → 3 字节 MSB 先行（ADR-016，
  与 can/i2c 同构）。
