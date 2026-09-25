# Ethernet 协议模块（`decode.py` / `encode.py`）

> Ethernet 10BASE-T（IEEE 802.3 Clause 7/14，10 Mbit/s）被动解码：从 TD+/TD−
> 数字差分对恢复 Manchester 编码的 MAC 帧。解码吃**数字跳变流**
> （DigitalWave，两通道），编码产出同一表示——构成往返测试对
> （`tests/property/test_ethernet_roundtrip.py`，矩阵 ET1–ET11 见
> docs/60-testing.md）。
>
> **诚实不支持**：100BASE-TX 及更高速率（4B/5B + MLT-3 三电平、125 Mbaud）
> 信号形状完全不同，`speed` 参数仅收 `10m`；q-in-q 多层 VLAN tag 只透传
> 单层（内层 0x8100 不递归解析，如实按 EtherType 呈现）。

## 信号模型

10BASE-T 差分对：发送期间 TD+/TD− 恒反相（差分 ±V，两电平），**空闲 =
无差分信号**（两线同电位，数字探头上双双读 0；NLP 链路脉冲不在本解码器
范围）。Manchester 双相码 @10 Mbit/s（位时间 100 ns，半位 50 ns）：

- **每位中间必有跳变，跳变方向定义位值**。极性约定（编码器/解码器自洽，
  本插件采用 IEEE 802.3 惯例）：**位中间 低→高（TD−→TD+）= 1，高→低 = 0**；
  同值连续位在位边界处有一个额外跳变，位值翻转处无边界跳变。探头/PHY 极性
  接反 → 全部落值取反，编码与解码同时取反仍自洽（被动解码本就需标定）。
- 字节线上 **LSB 先行**，多字节字段 MSB 字节先行；前导码 7×0x55（线上
  1010…全程交替）+ SFD 0xD5（线上 1010_101**1**，末两位打破交替 = 帧起点
  标志）+ MAC 帧 + FCS-4。合法帧 64..1518 字节（含 FCS；单 VLAN tag 上限
  1522），帧间最小间隔 IFG = 96 位。
- **差分包络**：`TD+ XOR TD−` 为 1 当且仅当正在发送——包络上升 = 前导码
  首半位起点、下降 = FCS 末半位终点，帧间空闲即包络间隙。这是本解码器的
  帧定界基石（IFG 即天然的帧边界恢复点）。
- MAC 帧：dst(6)/src(6)/Type-or-Length(2)。≥0x0600 → EtherType II；
  ≤1500 → 长度域 + LLC。负载 46..1500，不足 46 由发送方补零填充；FCS =
  CRC-32（poly 0x04C11DB7 反射实现，即 zlib crc32），线上低字节在前、
  每字节 LSB 先行，覆盖 dst..payload。

## 编码器（encode.py）

`encode_ethernet(frames, *, speed="10m", ifg_bits=96, preamble_bits=56,
jitter_ui=0.0, drift_ppm=0.0, fcs_error_at=None, runt_at=None,
extra_bits_at=None, seed=None) -> DigitalWave("TD+","TD-")`：

- `frames` 每项 `(dst_mac, src_mac, ethertype_or_len, payload_bytes)`，
  MAC 用 48 位 int 或 6 字节序列；长度域帧要求 length == len(payload)
  （配置错误即 ValueError，fail fast）。
- 逐帧组装 FCS 前字节（不足 60 补零至最小帧）+ CRC-32 FCS（低字节在前），
  与字节流 LSB 先行展开为位流，每位展开两半位电平、仅记录变化沿 →
  `DigitalWave.from_segments` 压缩；TD− 恒为 TD+ 反相。
- 扰动参数：`ifg_bits`（<2 按 2 位实现——线路须可分辨地回空闲才能分帧）、
  `preamble_bits`（8 的倍数，SFD 恒附加；调小即「前导码缺损」样本）、
  `jitter_ui`（每沿 ±0.25×UI 均匀抖动、保单调）、`drift_ppm`（发端位时间
  整体缩放）、`fcs_error_at`（FCS 翻一位 → `fcs`）、`runt_at`（截断到
  32 字节 → `runt`）、`extra_bits_at`（尾部多 1 位 → `alignment`）。

## 解码器（decode.py）

跳变驱动（ADR-005），不重采样：

1. **包络分段**：合并两通道跳变流，取 `TD+ XOR TD−` 的极大区段为候选帧；
   短于 8 位的区段按毛刺/链路脉冲发 `ethernet.warn`。恢复点 = 下一个包络
   段，单帧缺陷绝不中断后续帧（ADR-004）。
2. **半位时钟恢复**：包络段内极性线（TD+）跳变间隔 ∈ {T2, 2T2}（同值位
   对产生 T2，位值翻转产生 2T2）；`T2 = 间隔 < 1.5×最小间隔` 群体的中值
   （uart auto-baud 同款）。纯交替位流（无同值位对）T2 估计退化 ×2——
   帧必含 SFD，故正常帧不受影响；无 SFD 的纯前导码采集属该边界。
3. **逐位解码**：期望中间跳变 = 上一实测跳变 + 2·T2（首位于包络起点 +
   T2），容差 ±0.5·T2；同值位对的边界跳变在 +1·T2 处、落在容差之外不会
   误吞。逐位重锚使发端钟差逐位吸收、不累积。中间跳变缺失 → `code-violation`
   （位网格失效，本段作废）。位中低→高 = 1（IEEE 802.3 惯例）。
4. **SFD 定界**：从位 0 起扫描**首个相邻同值位对**（前导码全程交替、
   SFD 末两位 1,1）——对前导码缺损/相位未知天然鲁棒（采集从半途开始也能
   同步）。前 64 位内无同值位对 → `preamble` 错误，按整段数据兜底解读。
5. **字节组装与 MAC 解析**：LSB 先行装字节；非整字节余位 → `alignment`。
   dst/src/Type-or-Length；≥0x0600 → EtherType（0x8100 → 单 VLAN tag，
   记 `vlan/vid` 并后移解析内层 EtherType）；≤1500 → 长度域 + LLC。
6. **帧检验**：帧长 < 64 → `runt`（结构不可信，不做 FCS 校验、`fcs_ok=None`）；
   > 1518（VLAN 帧 1522）→ `giant`；FCS-4 CRC-32 不符 → `fcs`（数值照常
   解出）；长度域帧声明长度 > 实际 → `length`，< 实际 → 多余字节按填充
   剔除并记 `padded`。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `tdp` | `""` | TD+ 通道名（空 = 第 1 通道） |
| `tdm` | `""` | TD− 通道名（空 = 第 2 通道；须与 TD+ 不同通道） |
| `speed` | `10m` | 线速率；仅 `10m`（10BASE-T）。100BASE-TX（4B/5B + MLT-3）及更高速率 unsupported |

## 事件

`ethernet.frame`（单类多 kind，can 先例；`ethernet.warn` 共用载体）：

| 字段 | 含义 |
|---|---|
| `dst_mac` / `src_mac` | 6 字节大端整数（呈现为冒号十六进制） |
| `frame_len` | 线上帧总字节数（dst..FCS；runt/giant 判定基准） |
| `t_or_l` | 头部 Type-or-Length 原始 16 位值 |
| `llc` / `length` | True = 长度域帧（≤1500）；`length` 为声明长度（非 LLC 恒 0） |
| `ethertype` | 解析后 EtherType（VLAN tag 后移；LLC 帧恒 0） |
| `vlan` / `vid` | 0x8100 单 tag 透传；vid = tag 内 12 位 VLAN id |
| `payload` | 帧负载字节（LLC 帧按声明长度剔除填充；EtherType 帧含发送方补零原样携带——填充在 L2 不可判定，由上层按自身长度字段裁剪） |
| `padded` | 存在可判定的填充：LLC 帧实际字节 > 声明长度（多出部分即填充，已剔除）；声明 == 实际且 < 46（发送方未按规范填充，照实记录）；EtherType 帧恒 False（不足 46 的帧已落入 runt 分支） |
| `fcs_ok` | CRC-32 校验结果；None = 未校验（runt） |

错误码表：`fcs`（CRC-32 不符）/ `runt`（< 64B）/ `giant`（> 1518B，
VLAN 1522）/ `alignment`（包络非整位或位流非整字节）/ `code-violation`
（中间跳变缺失、包络段过短）/ `preamble`（64 位内无 SFD 交替打破点）/
`length`（LLC 声明长度 > 实际收到）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`ethernet.frame`→`以太网帧`、`ethernet.warn`→`以太网!`；
  内容列 = label（`dst > src [vlanN] type=0x…/len=… [NB] [PAD]`）。
- CSV 专有列（并集内独特）：`dst_mac`、`src_mac`、`etype`、`vid`、`llc`、
  `frame_len`、`padded`、`eth_data_hex`（前 16 字节十六进制 + `…+NB` 摘要，
  1500B 负载不整格倾倒）。
- 时序图 span：参与（`plot_family=true`）；run_decode 摘要 preview：
  `ethernet.frame`。
- payload 提取器（ADR-016）注册于 family `ethernet`——上游分层链
  （ethernet → ipv4 → …）的挂载点。
