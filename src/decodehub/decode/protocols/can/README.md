# CAN 协议模块（`decode.py` / `encode.py`）

> CAN 2.0A/2.0B（ISO 11898-1 / Bosch CAN 2.0B）被动解码。输入单端位流
> （CAN_H / CAN_L / 收发器 CAN_RX 任一探头），解码吃数字跳变流
> （DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_can_roundtrip.py`，矩阵 CA1–CA9 见 docs/60-testing.md）。

## 信号模型

显性(dominant)=0、隐性(recessive)=1；空闲与帧间为隐性。缺省电平低=显性
（CAN_L 探头 / 收发器 RX 位值直读）；CAN_H 阈值取样（高=显性）勾 `invert`。
异步 NRZ 无时钟线：**每个 隐→显 沿做硬同步**（真接收机语义——SOF、填充位、
ACK 槽都会重同步），在 `sample_point`（缺省 75%）处采样。同步点间隔 ≤6 位
（5 连同填充保证），发端钟差被逐段吸收。

帧结构（MSB 先行）：SOF + 仲裁（11 位 ID + RTR；扩展帧 SRR/IDE 后再 18 位
ID + rtr）+ 控制（r1/r0 + DLC）+ 数据 0–8 字节 + CRC-15（poly 0x4599，覆盖
SOF..数据的未填充位流）+ CRC 定界 + ACK 槽 + ACK 定界 + EOF(7 隐性)。
SOF..CRC 为填充域（5 连同取反插填充位）；定界/ACK/EOF 不填充。

## 编码器（encode.py）

语义帧列表（id/ext/remote/dlc/data，可选 acked/crc_error/stuff_error/fdf）→
原始位流 + CRC-15 → 5 连同填充 → NRZ 电平段（仅记录变化沿）→
`DigitalWave.from_segments`。扰动参数：`crc_error` 翻转 CRC 末位；`stuff_error`
撤掉首个填充位（接收端见 6 连同）；`acked=False` ACK 槽保持隐性；`fdf`
置 r0 隐性构造 CAN FD 帧（解码端告警跳过）；`drift_ppm` 按帧缩放位时间。
帧间 = 3 位帧间隔 + `idle_bits`。

## 解码器（decode.py）

两级流水（ADR-005 跳变驱动，不重采样）：

1. **位采样**：取隐→显沿序列做硬同步锚点，两锚点之间按 `t_next += bit_t`
   锚定推进采样点，落在下一锚点处及其后的采样作废（硬同步接管）；末锚点后
   采样至采集视界 `t_end`。
2. **帧解析**：填充域内维护 5 连同游程去填充（6 连同 = stuff 错误 → 位流
   对齐失效，本帧立即作废并重同步到 ≥10 连续隐性位）；按字段定位
   ID/RTR/IDE/DLC/数据/CRC，r0 隐性（FDF）→ CAN FD 告警 + 跳过重同步，
   DLC>8 经典 CAN 非法定义 → form 作废；**CRC 序列末游程为 5 时，紧随的
   定界符前填充位被单独消费**（ISO 填充域含 CRC 末位）；CRC 域后转原始
   位流读定界/ACK 槽/EOF（不填充），EOF 期间显性 = 错误帧覆盖。
3. 帧间隔 ≥3 隐性位后才接受新 SOF；期间显性位 → error/overload flag 告警
   （每个显性脉冲段一条）并重同步。
4. 已知边界：CAN FD 不解码（FDF 告警后跳过）；**采集从帧中段开始时**首个
   垃圾帧按 SOF 候选尽力解析（crc/form/truncated 标注），且可能吞并紧随其
   后、帧间隔不足 10 隐性位的帧——触发点建议对准总线空闲，空闲边界后必恢
   复（CA10 有专项用例）；错误主动封顶错误帧（6 显 + 8 隐）不做事件化拆解，
   仅以 error-frame 标注。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `rx` | 第 1 通道 | CAN 位流通道名 |
| `baud` | `500000` | 位速率 Hz |
| `sample_point` | `0.75` | 采样点位置（位周期比例，0.5–0.9） |
| `invert` | `False` | 电平取反（CAN_H 探头高=显性时勾选） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `can.frame` | `fmt / identifier / remote / dlc / data_bytes / acked / crc_ok` | 每帧一个；`fmt` = std/ext；远程帧 `data_bytes` 恒空 |
| `can.warn` | — | CAN FD 帧跳过 / 帧作废（填充错且 ID 未解出）/ 帧截断（仲裁未完成）/ 帧间隔显性位 |

错误码表：`stuff`（6 连同，帧作废重同步）、`form`（SRR/r1/DLC>8/定界违例）、
`no-ack`（ACK 槽隐性）、`crc`（CRC-15 不符，数值照常解出）、`truncated`
（采集尾截断）、`can-fd`（FD 帧，本实现不解码）、`error-frame`（EOF/帧间隔
显性位）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`can.frame`→`CAN`、`can.warn`→`CAN!`；内容列 = label
  （如 `std 0x1AB [2] DE AD`、`ext 0x18FF0102 [8] 01 …`、`std 0x100 RTR [8]`）。
- CSV 专有列：`identifier`、`remote`（DATA/RTR）、`dlc`、`acked`（ACK/-）、
  `data_hex`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `can.frame`。payload 提取：`data_bytes` → bytes（ADR-016，与 i2c 同构）。
