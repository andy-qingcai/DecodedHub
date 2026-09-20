# CAN 协议模块（`decode.py` / `encode.py`）

> CAN 2.0A/2.0B + CAN FD（ISO 11898-1 / Bosch CAN 2.0B；FD 按
> ISO 11898-1:2015，含 stuff-bit counter，非 Bosch 1.0 旧版）被动解码。
> 输入单端位流（CAN_H / CAN_L / 收发器 CAN_RX 任一探头），解码吃数字跳变流
> （DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_can_roundtrip.py`，矩阵 CA1–CA10 / CF1–CF9 见
> docs/60-testing.md）。

## 信号模型

显性(dominant)=0、隐性(recessive)=1；空闲与帧间为隐性。缺省电平低=显性
（CAN_L 探头 / 收发器 RX 位值直读）；CAN_H 阈值取样（高=显性）勾 `invert`。
异步 NRZ 无时钟线：**每个 隐→显 沿做硬同步**（真接收机语义——SOF、填充位、
ACK 槽都会重同步），在 `sample_point`（缺省 75%）处采样。同步点间隔 ≤6 位
（5 连同填充保证），发端钟差被逐段吸收。

经典帧结构（MSB 先行）：SOF + 仲裁（11 位 ID + RTR；扩展帧 SRR/IDE 后再
18 位 ID + rtr）+ 控制（r1/r0 + DLC）+ 数据 0–8 字节 + CRC-15（poly 0x4599，
覆盖 SOF..数据的未填充位流）+ CRC 定界 + ACK 槽 + ACK 定界 + EOF(7 隐性)。
SOF..CRC 为填充域（5 连同取反插填充位）；定界/ACK/EOF 不填充。

CAN FD 帧：FDF 位于经典 r0 位（隐性 = FD；扩展帧位于 r1 位、r0 位变 res），
帧序 FDF/res/BRS/ESI + DLC；DLC 9–15 → 12/16/20/24/32/48/64 字节（0–8 不变）；
FD 无远程帧（RTR 位变 RRS，恒显性）。与经典 CAN 的三点算法差异：

1. **CRC 覆盖含动态填充位的线码流**（SOF..数据末位；经典 CAN 覆盖去填充
   位流）；负载 ≤16 字节用 CRC-17（poly 0x1685B），≥20 字节用 CRC-21
   （poly 0x102899）；
2. CRC 前有 4 位 SBC：3 位格雷码（动态填充计数 mod 8）+ 偶校验位；
3. SBC+CRC 域改用**固定填充**——每 4 位域位后 + 末位后各插一颗取反前位的
   填充位（位置固定、与内容无关；CRC17 共 6 颗 / CRC21 共 7 颗）；动态填充
   域仍止于数据末位（含数据末 5 连同时 SBC 前的尾随填充位）。

**双位速率**：BRS 位仍按仲裁速率收发，其采样点（SSP）之后 ESI..CRC 定界符
按 `data_baud` 传输，定界符采样点后 ACK 起切回仲裁速率。解码器在位采样器
内做位时间切换（SSP 处收口），编码器按位标注仲裁/数据相位。

## 编码器（encode.py）

语义帧列表（id/ext/remote/dlc/data，可选 acked/crc_error/stuff_error）→
原始位流 + CRC-15 → 5 连同填充 → NRZ 电平段（仅记录变化沿）→
`DigitalWave.from_segments`。FD 帧：`fdf=True`（+ 可选 `brs`/`esi`/
`sbc_error`，无远程帧，载荷长度须与 DLC 映射一致）——CRC-17/21 覆盖含填充
位的线码流，SBC 格雷码 + 偶校验，固定填充逐颗插入，逐位标注仲裁/数据相位。
扰动参数：`crc_error` 翻转 CRC 末位；`stuff_error` 撤掉首个填充位（接收端见
6 连同）；`sbc_error` 翻转 SBC 格雷码位（FD）；`acked=False` ACK 槽保持隐性；
`drift_ppm` 按帧缩放位时间（仲裁与数据相位同比例）。帧间 = 3 位帧间隔 +
`idle_bits`。

## 解码器（decode.py）

两级流水（ADR-005 跳变驱动，不重采样）：

1. **位采样**：逐位采样器取隐→显沿序列做硬同步锚点，两锚点之间按
   `t_next += bit_t` 锚定推进采样点，落在下一锚点处及其后的采样作废（硬同步
   接管）；末锚点后采样至采集视界 `t_end`。`switch_rate` 在 BRS / CRC 定界
   符采样点（位元结束处）切换仲裁/数据位时间；作废帧后 `reset_rate` 仅改位
   时间，等下个隐→显沿硬同步。
2. **帧解析**：动态填充域内维护 5 连同游程去填充（6 连同 = stuff 错误 →
   位流对齐失效，本帧立即作废并重同步到 ≥10 连续隐性位）；FDF 隐性 → FD
   路径：DLC 映射载荷长度、去填充（含数据末尾随填充位）、SBC 格雷码还原 +
   偶校验核对（不符 = sbc 错误）、固定填充按位置弃置（极性错仅标注，不破坏
   对齐）、CRC-17/21 校验；经典路径按字段定位 ID/RTR/IDE/DLC/数据/CRC-15，
   DLC>8 经典 CAN 非法定义 → form 作废；**经典 CRC 序列末游程为 5 时，
   紧随的定界符前填充位被单独消费**（ISO 填充域含 CRC 末位）；CRC 域后转
   原始位流读定界/ACK 槽/EOF（不填充），EOF 期间显性 = 错误帧覆盖。
3. 帧间隔 ≥3 隐性位后才接受新 SOF；期间显性位 → error/overload flag 告警
   （每个显性脉冲段一条）并重同步。
4. 已知边界：**采集从帧中段开始时**首个垃圾帧按 SOF 候选尽力解析（按当前
   FDF 位走经典或 FD 路径，crc/form/sbc/truncated 标注），且可能吞并紧随其
   后、帧间隔不足 10 隐性位的帧——触发点建议对准总线空闲，空闲边界后必恢
   复（CA10 有专项用例）；错误主动封顶错误帧（6 显 + 8 隐）不做事件化拆解，
   仅以 error-frame 标注；BRS=1 帧的数据相位钟差按 `data_baud` 单一标称值
   假设（未建模数据相位独立的钟差漂移）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `rx` | 第 1 通道 | CAN 位流通道名 |
| `baud` | `500000` | 仲裁相位位速率 Hz |
| `data_baud` | `2000000` | CAN FD 数据相位位速率（BRS=1 帧的 ESI..CRC 定界符） |
| `sample_point` | `0.75` | 采样点位置（位周期比例，0.5–0.9） |
| `invert` | `False` | 电平取反（CAN_H 探头高=显性时勾选） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `can.frame` | `fmt / identifier / remote / dlc / data_bytes / acked / crc_ok / fd / brs / esi` | 每帧一个；`fmt` = std/ext；`fd=True` 为 CAN FD 帧（`dlc` 为线上原始 DLC 值，FD 帧 `data_bytes` 长度按 DLC 映射）；远程帧 `data_bytes` 恒空 |
| `can.warn` | — | 帧作废（填充错且 ID 未解出）/ 帧截断（仲裁未完成）/ 帧间隔显性位 |

错误码表：`stuff`（6 连同 / 固定填充位极性错，前者帧作废重同步）、`form`
（SRR/r0/res/RRS/DLC>8/定界违例）、`no-ack`（ACK 槽隐性）、`crc`（CRC-15/17/21
不符，数值照常解出）、`sbc`（FD 填充计数格雷码/奇偶不符）、`truncated`
（采集尾截断）、`error-frame`（EOF/帧间隔显性位）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`can.frame`→`CAN`、`can.warn`→`CAN!`；内容列 = label
  （如 `std 0x1AB [2] DE AD`、`std FD 0x1AB BRS [9] 00 …`、
  `ext 0x18FF0102 [8] 01 …`、`std 0x100 RTR [8]`）。
- CSV 专有列：`identifier`、`remote`（DATA/RTR）、`dlc`、`brs`（FD/BRS）、
  `acked`（ACK/-）、`data_hex`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `can.frame`。payload 提取：`data_bytes` → bytes（ADR-016，与 i2c 同构）。
