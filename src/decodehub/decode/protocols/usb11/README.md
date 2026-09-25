# USB 1.1 协议模块（`decode.py` / `encode.py`）

> USB 1.1 低速/全速（LS 1.5 Mbps / FS 12 Mbps）差分对 D+/D− **被动包级解码**。
> 范围：包 = SYNC / PID / token / SOF / data / handshake / EOP；不做事务状态机、
> 枚举、hub 语义、split/微帧/高速（HS）。解码吃 D+/D− 双通道数字跳变流
> （DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_usb11_roundtrip.py`，矩阵 USB1–USB11 见
> docs/60-testing.md）。

## 信号模型

差分对电平 → 线状态（`speed` 决定 J/K 极性）：

| 状态 | D+ | D− | FS（`speed="fs"`） | LS（`speed="ls"`） |
|---|---|---|---|---|
| J（空闲） | 1 | 0 | J | K |
| K | 0 | 1 | K | J |
| SE0 | 0 | 0 | 复位/EOP | 复位/EOP |
| SE1 | 1 | 1 | 非法（`se1`） | 非法（`se1`） |

即 FS：J = D+ 高；LS：J = D− 高（编码/解码同用 `bitops.line_levels` /
`levels_to_state` 映射）。NRZI：数据位 0 → J↔K 翻转、1 → 保持，空闲 J；
位填充：PID 起至 CRC 止，6 连 1 后插一颗 0（SYNC 与 EOP 不填充）——因此
**包内每 ≤7 位必有一次翻转**，是逐沿锚定的物理前提。

包结构（LSB 先行，CRC 除外）：

- **SYNC**：8 位 `00000001` → 线码 KJKJKJKK（前 7 位逐位翻转）；
- **PID**：4 位 PID + 4 位反码。IN=0x69 / OUT=0xE1 / SETUP=0x2D / SOF=0xA5 /
  DATA0=0xC3 / DATA1=0x4B / DATA2=0x87 / MDATA=0x0F / ACK=0xD2 / NAK=0x5A /
  STALL=0x1E / NYET=0x96 / PRE=0x3C；
- **token**（IN/OUT/SETUP）：addr[6:0] + endp[3:0]（11 位，LSB 先行）+ CRC5；
- **SOF**：11 位帧号（LSB 先行）+ CRC5。CRC5 = x⁵+x²+1（0x05），init 0x1F，
  无反射，按线上位序（addr/endp/frame 的 LSB 先行序）计算，**取反后 MSB
  先行上线**（bit4 最先）；
- **data**（DATA0/1/2/MDATA）：0–1023 字节（每字节 LSB 先行）+ CRC16 =
  x¹⁶+x¹⁵+x²+1（反射 0xA001），init 0xFFFF，逐位反射计算与按字节查表等价，
  **取反后 MSB 先行上线**（bit15 最先）。负载长度无显式字段，由 EOP 界定；
- **handshake**（ACK/NAK/STALL/NYET；PRE 仅识别包型，不做 hub 语义）：PID
  即整包；
- **EOP**：SE0 × 2 位时间后回 J（LS 经 hub 反射后 SE0 更长，解码不限时长，
  仅要求 ≥0.5 位时间且回 J）。

## 编码器（encode.py）

`encode_usb11(packets, *, speed="fs", stuff_error=False, corrupt_crc=None,
corrupt_pid=False, no_eop=False, idle_bits=2, drift_ppm=0.0)`：语义包列表 →
PID 反码字节 / 域位流（LSB 先行）→ CRC5/CRC16（取反、MSB 先行上线）→
6 连 1 填充 → NRZI 线状态序列（SYNC 固定 KJKJKJKK）→ D+/D− 差分电平段
（仅记录变化沿，`DigitalWave.from_segments` 压缩；通道 "D+"/"D-"）。
帧间 = EOP + 2+`idle_bits` 位空闲 J，前导 4 位空闲。

扰动参数（测试注入真实缺陷）：`stuff_error` 撤掉首个填充位（须构造首个
填充位后随 1 的负载，如含 0x7F 字节，接收端才见 6 连 1 后非 0）；
`corrupt_crc="crc5"|"crc16"` 翻转对应 CRC 上线值 LSB（无该域的包不受影响）；
`corrupt_pid` 翻转 PID 反码半字节 LSB（→ 反码校验失败）；`no_eop` 省略 EOP
的 SE0；`drift_ppm` 按包整体缩放位时间。`stuff_error` / `no_eop` /
`corrupt_crc` / `pid_error` 均可按包覆盖（包字典同名键优先）。纯函数、
无随机数/IO；非法包描述（越界 addr/frame、超长 data、未知 PID/type）抛
ValueError（配置错误 fail fast）。

## 解码器（decode.py）

跳变驱动，不重采样（ADR-005），两级流水：

1. **线状态流**：D+/D− 双通道沿按时刻归并（同刻沿合并、无变化沿丢弃）→
   抽象状态（J/K/SE0/SE1）跳变序列。NRZI 翻转只发生在位边界 → 相邻跳变
   间隔 `round(Δt/bit_t)` 即其间位数。
2. **包解析**：狩猎空闲 J（或残 SE0）后的 K 沿作 SYNC 候选。SYNC 校验：
   7 个沿状态严格交替 KJKJKJKK，且 6 个位间隔与中位数偏差 ≤ `tolerance`
   （缺省 0.35），中位数位时间落在标称速率 0.5–2× 内（fs/ls 不混接：错配
   速率诚实解出空集）。位时间逐包重估——钟差只在 ≤8 位的翻转间隔内累积
   （填充保证），被逐沿锚定吸收；包内不再做失锁判据，位对齐若真被破坏会
   以 CRC/截断/EOP 错误的形式暴露。SYNC 第 8 位（保持位）挂在首跳变位距
   里作"债"扣除。位流经去填充（6 连 1 后的 0 弃置；非 0 → `bitstuff`，
   该位保留、同游程只报一次——因此注入位填充错的载荷位仍可原样恢复）。
   PID 反码校验失败或 PID 值不可识别 → `pid`（反码失败但 PID 可识别时仍
   按该类型解析）。token/SOF 域收满 16 位后校验 CRC5；data 读至 SE0（
   >1023 字节仍未终止 → `no_eop`，负载体裁前 1023 字节），末 16 位为
   CRC16。EOP = SE0（≥0.5 位时间）后回 J；缺席/过短/不回 J → `no_eop`。
   采集尾截断 → `truncated`（已收满的域照常解出，crc_ok=False）。

解码错误一律是事件字段（ADR-004），**永不中断**；恢复点 = 下一个 SYNC
（`no_eop` 的冒犯沿不消费、留给狩猎，后续包不受影响）。长时间 SE0 = 总线
复位，属事务层语义，包级不产生事件。建议采集过采样 ≥4× 位率。

## 参数

| 参数 | 类型 | 缺省 | 含义 |
|---|---|---|---|
| `dp` | str | `""` | D+ 通道名（空 = 第 1 通道） |
| `dm` | str | `""` | D− 通道名（空 = 第 2 通道） |
| `speed` | enum(fs/ls) | `"fs"` | 总线速率：fs=12 Mbps（J = D+ 高）/ ls=1.5 Mbps（J = D− 高） |
| `tolerance` | float(0.05–0.9) | `0.35` | SYNC 位间隔一致性与位时间估计容差（相对偏差；另以标称速率 0.5–2× 界定，fs/ls 不混接） |

## 事件

单类多 kind（`Usb11Event`），扩展字段：`pid`（PID 助记名）、`pid_byte`
（线上 8 位 PID 字节）、`addr`/`endp`（token）、`frame`（SOF）、
`data_bytes`（data 负载）、`crc_ok`（True/False；handshake 无 CRC 域或
校验未完成为 None）。

| kind | 中文名 | 内容 | ann_class |
|---|---|---|---|
| `usb11.token` | USB·令牌 | `IN 0x7F.15`（addr.endp） | start（有错 → err） |
| `usb11.sof` | USB·SOF | `SOF 1234` | start（有错 → err） |
| `usb11.data` | USB·数据 | `DATA0 [8] A1 B2 …` | data（有错 → err） |
| `usb11.handshake` | USB·握手 | `ACK` 等 | ack（有错 → err） |
| `usb11.warn` | USB! | 残包 / SE1 / 未识别 PID | warn |

错误码表：

| 错误码 | 语义 |
|---|---|
| `bitstuff` | 6 连 1 后的位非 0（该位保留，同游程只报一次；载荷位仍可原样恢复） |
| `pid` | PID 反码校验失败，或 PID 值不可识别（保留值 0x0/0x4/0x8） |
| `crc5` | token/SOF 的 CRC5 校验失败（字段值照常解出） |
| `crc16` | data 的 CRC16 校验失败（负载字节照常解出） |
| `no_eop` | 域收满后不见 SE0 / SE0 过短或不回 J / data 超 1023 字节未终止 |
| `se1` | 出现非法差分状态 D+=D−=1（连续游程合并为一个 warn） |
| `truncated` | 采集尾截断或域未收满（提前 EOP / 负载未落在字节边界） |

## 呈现约定

- 表格：kind 中文短名如上；内容列 = `detail_fn`（label 原文）。
- CSV 专有列（`usb_` 前缀，全并集内独特）：`usb_pid`、`usb_addr`、
  `usb_endp`、`usb_frame`、`usb_data`（负载十六进制）、`usb_crc`
  （OK/ERR；handshake 或未完成为空）。
- 时序图：`plot_family` 缺省开启，五个 kind 均画 span。
- preview：`usb11.token` / `usb11.sof` / `usb11.data` / `usb11.handshake`。
- 载荷提取（ADR-016）：family `usb11` → `usb11.data` 的 `data_bytes`。

## 已知局限

- 只做包级：事务状态机、枚举、hub 语义、split/微帧/HS（480 Mbps）不在
  范围；PRE 只识别包型。
- D+/D− 非同步采样时，单通道沿错位会产生瞬时伪状态（如一拍 SE0 毛刺）；
  EOP 判据（SE0 ≥0.5 位时间且回 J）可吸收多数毛刺，但仍建议同源同步采样。
- 长时间 SE0（总线复位）与 LS connect/preamble 语义不产生事件。
