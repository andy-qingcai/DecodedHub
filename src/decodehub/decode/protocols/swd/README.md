# SWD 协议模块（`decode.py` / `encode.py`）

> ARM Serial Wire Debug 两线调试口（IHI0031 ADIv5 §4.4；ADIv6 包格式相同）。
> 解码吃数字跳变流（DigitalWave），编码产出同一表示——构成往返测试对
> （`tests/property/test_swd_roundtrip.py`，矩阵 W1–W11 见 docs/60-testing.md）；
> 真实采集回归见 `tests/integration/test_swd_real_capture.py`（W12，可选样本）。

## 信号模型

两线：**SWCLK**（host 驱动时钟）+ **SWDIO**（双向数据，LSB 先行）。发送方在
SWCLK **下降沿**驱动 SWDIO，接收方在**上升沿**采样（`sample_edge` 可反选）。
空闲电平：SWDIO 低（host 驱动）；SWDIO 连续 >50 时钟（≥51）高 = **line reset**。

一个包（transfer）= 46 个采样时钟：

| 段 | 时钟 | 驱动方 | 内容 |
|---|---|---|---|
| 请求 | 8 | host | `start=1, APnDP, RnW, A2, A3, P(偶), stop=0, park=1` |
| turnaround | 1 | 双方释放 | 方向切换，电平不定 |
| ACK | 3 | target | OK=001 / WAIT=010 / FAULT=100（LSB 先行） |
| 数据 | 33 | 读=target / 写=host | 32 位数据（LSB 先行）+ 1 位偶校验 |

**校验位极性（IHI0031 B4.2.2，偶校验约定）**：被校验位 1 的个数为**奇** →
奇偶位=1，偶 → 0，即含奇偶位后总 1 数为**偶**。请求校验位覆盖
APnDP/RnW/A2/A3，数据校验位覆盖 32 位数据。

方向细节：**读**包 ACK 与数据相之间无 turnaround（目标持续驱动），数据后 1 个
turnaround 交还 host；**写**包 ACK 后先 1 个 turnaround 再由 host 驱动数据。

## 编码器（encode.py）

语义包列表（apndp/rnw/addr/ack/data，可选 reset）→ 逐时钟展开为电平段，仅记录
**变化沿** → `DigitalWave.from_segments` 压缩。每时钟 = 下降沿驱动本位 + 半周期后
上升沿；turnaround 时钟不驱动（SWDIO 保持，模拟释放/上拉）。扰动参数：
`req_parity_error` / `data_parity_error` 翻转对应校验位即得错误样本；`reset`
在包前置 line reset（并自动补空闲，给出干净的下一包起始边界）；`jtag_to_swd`
在包前置附着序列（值为 TAP 复位高时钟数，随后发 16 位魔数 0xE79E 并补空闲）。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：取 SWCLK 采样沿（缺省上升沿）得到采样点序列，
逐点 `level_at` 读 SWDIO，跑五态状态机 IDLE → REQ(8) → TURN → ACK(3) →
[TURN] → DATA(33) → [TURN]：

1. **高电平游程计数**（全状态有效）：连续高 ≥`reset_clocks` → `swd.reset`
   事件（每游程一次，clocks=触发阈值时刻计数）；被打断的半包静默丢弃。
2. **请求帧校验与游程锚定**：请求起始位只在每个高电平游程内锚定一次——
   游程中途不再重复取 8 位窗口，避免复位游程尾部与后续包位流粘连错位；
   8 位齐后 `stop==0 && park==1` 才有效，否则 `req-framing` 告警并回 IDLE
   （重同步恢复点 = 下一个高游程）；**全 1 的 8 位窗口静默弃置**——真请求
   stop 恒为 0，全 1 只可能是未达阈值的高游程，不刷告警。
3. **偶校验**（IHI0031 B4.2.2）：请求 4 字段位、数据 32 位分别校验（被校验位
   1 的个数为奇 → 校验位=1，含校验位总 1 数为偶），失败记 `req-parity` /
   `data-parity`，数值照常解出（ADR-004）。
4. **截断**：采集结束仍有半包 → `truncated`（请求阶段为 `swd.warn`，其后为
   带 `truncated` 的 `swd.transfer`）；level_at 冻结外推语义见 shared/waves。
5. **JTAG→SWD 附着序列**（IHI0031 B4.3.3）：line reset 阈值命中点向前窥探
   48 个采样点，若 >50 时钟高（TAP 复位）之后紧跟 16 位魔数 0xE79E（MSB
   先行，允许 TAP 复位拖长），发 `swd.jtag_to_swd` 事件并让魔数位流跳过
   SWD 状态机——不产生伪请求告警。窥探仅由阈值命中触发，既有协议依据，
   又天然排除普通报文撞上魔数的误报（真请求 stop=0 与魔数 b6=1 必然分叉）；
   TAP 复位高游程本身 >50 时钟，`swd.reset` 照常报告（魔数后通常还有一次
   真正的 line reset 激活 SW-DP）。
6. 已知边界：无 >50 高游程前导的裸魔数属 spec 外位流，按 `req-framing`
   告警呈现（不发序列事件）；SWD 无包间定界符，上述校验即全部重同步
   机制——损坏时钟计数会级联错位，这是被动解码的固有限制。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `clk` | 第 1 通道 | SWCLK 通道名 |
| `dio` | 第 2 通道 | SWDIO 通道名 |
| `sample_edge` | `rising` | SWDIO 采样沿（rising / falling） |
| `reset_clocks` | `51` | 连续高时钟数达到该值判为 line reset（规格要求 >50 个时钟，即 ≥51；默认 51 贴合规格） |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `swd.transfer` | `apndp / rnw / addr / ack / data` | 每请求包一个；`addr` 为字节地址（A[3:2]<<2）；`ack` = ok/wait/fault/bad/""；`data` 仅 OK 且完整时非空 |
| `swd.reset` | `clocks` | line reset；`t_end` = 阈值触发时刻 |
| `swd.jtag_to_swd` | — | JTAG→SWD 附着序列（>50 高时钟后紧跟 0xE79E）；span = 魔数 16 位 |
| `swd.warn` | — | 请求帧不合法 / 请求截断 |

错误码表：`req-parity`（请求校验错）、`data-parity`（数据校验错）、`wait` /
`fault`（目标应答，随 transfer 报告）、`ack-invalid`（非法 ACK 码型）、
`req-framing`（stop/park 不合法）、`truncated`（采集尾截断）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`swd.transfer`→`SWD`、`swd.reset`→`SWD·复位`、`swd.warn`→`SWD!`；
  内容列 = label（如 `AP R 0x4 = 0xDEADBEEF`、`DP R 0x0 [WAIT]`）。
- CSV 专有列：`apndp`（DP/AP）、`rnw`（R/W）、`addr`、`ack`、`data`。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `swd.transfer`、`swd.reset`。无 payload 提取（寄存器语义设备相关，i3c/avsbus 先例）。
