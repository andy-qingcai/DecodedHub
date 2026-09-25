# 1-Wire 协议模块（`decode.py` / `encode.py`）

> Maxim/ADI 1-Wire 单线总线（iButton / DS18B20 等）。解码吃**数字跳变流**（DigitalWave），
> 编码产出同一表示——两者构成往返测试对（`tests/property/test_onewire_roundtrip.py`）。

## 信号模型

单通道 DQ，开漏 + 上拉，空闲高电平，**LSB 先行**。主机以「时隙」为粒度收发位：

- **复位/presence**：主机拉低 ≥480µs 后释放；从机在释放后 15–60µs 内回 presence
  低脉冲（60–240µs）；无从机应答 = 线保持高；
- **写 0**：拉低整个 60µs 时隙；**写 1**：拉低 1–15µs（编码器取 6µs 典型值）后
  释放到时隙结束；
- **读**：主机拉低 ≥1µs 起始后释放，**≤15µs 处采样**（从机拉低 = 0，读 0 的从机
  保持点须覆盖采样点）；
- 时隙间恢复 ≥1µs；**Overdrive 模式全部时序 ÷10**（`overdrive` 参数）。
- ROM ID = family 1B + 序列 6B + CRC8，共 64 位，线上 LSB 先行；**CRC-8 Dallas**
  （poly x⁸+x⁵+x⁴+1，反射 0x8C，init 0x00）覆盖 family+序列（56 个线序位）。

## 编码器（encode.py）

`encode_onewire(payload, *, overdrive, reset, presence, jitter_ui, drift_ppm, seed)`：
语义序列 → 单通道（DQ）波形，仅记录**变化沿** → `DigitalWave.from_segments` 压缩。
payload 每项：`int` = 主机写字节；`{"read": v}` = 读时隙字节（主机起始 + 从机响应：
读 0 从机拉低至 0.42 时隙、覆盖 15µs 采样点）；`{"rom"/"rom_read"/"search":
(family, serial)}` = ROM 载荷（自动补 CRC-8；search 展开为 64×(位, 补, 选择) 三元组）。
扰动参数：`presence=False` 制造 no_presence 样本；项级 `"crc_error": True` 翻转 ROM
CRC 位；`jitter_ui` 每边 ±0.25×时隙 抖动（≤0.1 安全）；`drift_ppm` 全局时序漂移。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：

1. **槽狩猎**：对每个下降沿测低脉冲宽度——`< min_low_s` 判毛刺丢弃；
   `≥ rst_low_s`（overdrive 自动 ÷10）判复位；其余为时隙，在
   `fall + sample_s` 处用 `level_at` 采样（冻结外推，采样点越过 `t_end` → truncated）。
2. **复位**：释放后 `presence_s` 处采样——低 = presence（事件止于 presence 脉冲
   释放沿），高 = `no_presence` 错误字段、解码继续；presence 窗口内的从机沿不进
   槽状态机；复位丢弃半字节/半 ROM（重同步点，SWD 先例）。
3. **字节组装**：每 8 个时隙发 `onewire.byte`（LSB 先行打包 + 线序 bits）；方向由
   **命令上下文**推断——读时隙与写 1 电气不可区分（单线双向），Match ROM(0x55)
   后 64 位 = write、Read ROM(0x33) 后 64 位 = read、Search ROM(0xF0) 后 192 位 =
   search（细粒度 + 汇总双轨，i2c 先例）；其余命令后从机读的时隙按 write 报告
   （已知局限，方向仅 ROM 命令层语义）。
4. **ROM 恢复**：ROM 命令后的 64 位（search 为每三元组首位）→ `onewire.rom`
   （rom/family/serial + CRC-8 校验，错 → `crc` 字段）；search 不做树遍历，
   三元组流原样记入 `bits`。
5. **重同步**：时隙间空闲 > `gap_s`（缺省 10×slot_s）丢弃半字节重新对齐；
   采集尾半字节/半 ROM → `truncated` 事件。错误是事件字段（ADR-004），解码永不中断。

## 参数

| 参数 | 类型/缺省 | 含义 |
|---|---|---|
| `dq` | str，"" | DQ 通道名（空 = 第一个通道） |
| `overdrive` | bool，False | Overdrive 模式：全部时序阈值 ÷10 |
| `rst_low_s` | float，300e-6 | 复位判定的最短低电平（spec ≥480µs） |
| `slot_s` | float，60e-6 | 时隙长度 |
| `sample_s` | float，15e-6 | 时隙采样点（距时隙起始下降沿） |
| `presence_s` | float，70e-6 | 复位释放后 presence 采样点 |
| `min_low_s` | float，5e-7 | 毛刺门槛：更窄的低脉冲忽略不计槽 |
| `gap_s` | float，0.0 | 时隙间空闲重同步阈值（0 = 自动 10×slot_s） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `onewire.reset` | `presence` `low_s` | 复位 + presence 检测；t_end = presence 脉冲释放沿（无 presence 时为采样点） |
| `onewire.byte` | `value` `bits` `direction` | 8 时隙字节（LSB 先行）；direction ∈ write/read/search |
| `onewire.rom` | `rom` `family` `serial` `bits` `direction` | 64 位 ROM ID 汇总；Match/Read 的 `bits` = 64 位线序位流，Search = 192 位三元组流 |

错误码表：`no_presence`（复位无应答，解码继续）· `crc`（ROM CRC-8 不符，
数值照常解出）· `truncated`（采样点越过信号视界 / 采集尾半包 / presence 窗口
未到即采集结束）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`onewire.reset`→`1W·复位`、`onewire.byte`→`1W`、`onewire.rom`→`1W·ROM`；
  内容列 = label（`复位 presence` / `write 0x55` / `ROM 0x…`）。
- CSV 专有列：`onewire_dir` / `onewire_value` / `onewire_rom` / `onewire_presence`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：三种 kind 全含。
- 载荷提取（ADR-016）：`onewire.byte`/`onewire.rom` 的 bits → 字节（LSB 先行小端）。
