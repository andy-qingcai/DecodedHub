# eMMC 协议模块（`decode.py` / `encode.py`）

> JEDEC JESD84（e·MMC）嵌入式存储总线被动解码：CLK + CMD 必需，DAT0..7 可选
> （1/4/8 位总线）。解码吃数字跳变流（DigitalWave），编码产出同一表示——构成
> 往返测试对（`tests/property/test_emmc_roundtrip.py`，矩阵 EM13–EM16；
> 单元矩阵 EM1–EM12 见 `tests/unit/test_emmc_decoder.py` 与 docs/60-testing.md）。

## 信号模型

三类线：**CLK**（host 驱动时钟）、**CMD**（双向命令/响应，漏极开路仅初始化期）、
**DAT0..7**（双向数据，宽度 1/4/8）。发送方在 CLK **下降沿**驱动、接收方在
**上升沿**采样（`sample_edge` 可反选）；空闲态 CMD/DAT 均为高。

**命令/短响应帧 48 位（MSB 先行）**：

| 段 | 位 | 内容 |
|---|---|---|
| start | 1 | 0 |
| tx | 1 | 1=host 命令 / 0=设备响应 |
| 索引 | 6 | 命令编号（响应回显之；R3 恒 `111111`=63） |
| 参数/内容 | 32 | 命令参数 / 响应状态字（R1 状态、R3 OCR…） |
| CRC7 | 7 | poly x⁷+x³+x⁰（0x09），覆盖 start..参数 |
| end | 1 | 1 |

**R2 长响应 136 位**（CMD2/CMD9/CMD10）：start + tx=0 + CID/CSD 寄存器位
[127:1]（127 位）+ CRC7 + end。线 CRC 未定义校验语义（寄存器自带 CRC7 已含在
内容中），解码器不作主张。CRC7 锚定向：CMD0（0x40 00…00）→ 0x4A，即线上
末字节 0x95。

**数据块（LSB 先行）**：字节 n 的第 k 位落在 DAT[k mod w]、第 (8n+k)//w 个
数据时钟。块前各线 start=0 一拍，块后各线 16 拍 CRC16（poly x¹⁶+x¹²+x⁵+1
= 0x1021，初值 0，**每条 DAT 线独立计算**）+ end=1 一拍。CRC16 锚定向：
"123456789" → 0x31C3。

**写数据响应**：写块 end 后设备在 DAT0 回 3 拍状态 token（010=accepted /
101=crc 错 / 110=写错）；accepted 后 DAT0 拉低示忙（写编程），释放为高即
就绪。R1b 命令（CMD5/12/28/29/30/35/36/38/42）响应后同样以 DAT0 低电平示忙。

## 编码器（encode.py）

事务列表（cmd/arg/resp/resp_word/resp_payload/data/data_blocks/wr_status/
busy_clocks）→ 逐时钟展开为电平段、仅记录变化沿 → `DigitalWave.from_segments`
压缩。每时钟 = 下降沿驱动本拍电平（缺省全线空闲高）+ 半周期后上升沿。扰动
参数：`cmd_crc_error` / `resp_crc_error` / `data_crc_error`（翻转对应 CRC 得
错误样本）、`cmd_end_error`（end 位 0 → form 错）；事务级键可逐帧覆盖。
协议事实的对齐约束：写编程忙只在 accepted 后发生，忙结束（DAT0 释放为高）
后主机才允许发下一块起始位；数据命令响应恒为 R1。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：取 CLK 采样沿得到采样点序列，单遍循环内并行
跑三个状态机——CMD 帧解析、DAT 数据相解析、忙监视：

1. **CMD 帧解析**：CMD 空闲为高，start 位（0）天然重同步。见 start 后采 2 位
   定帧长（tx=1 → 48；tx=0 且最近主机命令 ∈ {2,9,10} → 136；否则 48），收满
   校验 CRC7 与 end 位，解码永不中断，恢复点 = 下一帧起始位。采集起点落在帧
   中部的残帧按 crc/form 诚实标注（CAN CA10 先例）。
2. **数据相解析**：主机数据命令完成时按 `_data_phase_of` 武装（方向/块长；
   CMD8 固定读 512B EXT_CSD、CMD19 写单字节、CMD6 由 arg 的 access 位细化，
   其余取 `block_len` 参数——块长由先行的 CMD16 设定，被动端不可知）。wait 态
   在"所有活跃 DAT 线同时为 0 且无未兑现的忙监视"时进入 bits；逐时钟按
   LSB 先行跨线分发重建字节流、同步推进每线 CRC16；写块后采 3 拍 DAT0 状态
   token。多块（CMD18/25）块后回 wait；CMD12 到达则当前块收尾后停。
3. **忙监视**：R1b 响应完成（仅无数据相命令）或写状态 token 完成后武装；
   DAT0 连续低 ≥`busy_clocks` 报 `emmc.busy`（武装后未见低电平前的高电平
   不解除——R1b 响应后的 NAC 间隙为高）。R1b 忙（宽 1 时同为全线低）之后
   协议上不接数据相，忙游程不算块起始——宽 1 时 busy 与起始位的线级歧义
   由此消解。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `clk` / `cmd` | 第 1/2 通道 | CLK / CMD 通道名 |
| `dat0`..`dat7` | 空 | DAT 线通道名；须从 DAT0 起连续映射，全空 = 纯命令/响应模式 |
| `sample_edge` | `rising` | CMD/DAT 采样沿 |
| `block_len` | `512` | 数据块字节数（CMD16 语义；CMD8 固定 512、CMD19/CMD6-写固定 1） |
| `busy_clocks` | `8` | DAT0 连续低 ≥N 时钟判忙 |

## 事件

| kind | 字段 | 说明 |
|---|---|---|
| `emmc.cmd` | `index / arg / crc_ok` | 每主机命令帧一个 |
| `emmc.resp` | `index / word / is_long / crc_ok / data_bytes` | 短响应带 `word`；R2 带 `data_bytes`=128 位寄存器内容 |
| `emmc.data` | `direction / width / data_bytes / status / block_no / crc_ok` | 每数据块一个；`status` 仅写相（ok/crc/wrerr） |
| `emmc.busy` | `clocks` | DAT0 忙游程（含 token 末位若为 0） |
| `emmc.warn` | — | 帧截断 |

错误码表：`crc`（帧 CRC7 / 每线 CRC16 校验错，数值照常解出）、`form`（end 位
非 1）、`truncated`（采集尾截断；此时 CRC 未完成校验，`crc_ok=True` 不作主张，
CAN 先例）、`wr-error`（写状态 token 报 crc/写错）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`emmc.cmd`→`eMMC`、`emmc.resp`→`eMMC·应答`、`emmc.data`→
  `eMMC·数据`、`emmc.busy`→`eMMC·忙`、`emmc.warn`→`eMMC!`；内容列 = label。
- CSV 专有列：`cmd_index / arg / resp_word / bus_width / blk_bytes / blk_hex /
  wr_status`（并集内独特）。
- 时序图 span 参与；run_decode 摘要 preview：`emmc.cmd / emmc.resp / emmc.data`。
- 载荷提取（ADR-016）：`emmc.data` 的块字节与 `emmc.resp`（R2）的寄存器内容
  经 `data_bytes` 提取。
