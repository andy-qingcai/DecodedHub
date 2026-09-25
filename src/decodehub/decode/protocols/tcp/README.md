# TCP 协议模块（`decode.py` / `encode.py`）

> TCP（RFC 9293）**分层链解码**：消费同源 `ipv4` 锁解出的
> `ipv4.packet`（**仅 protocol == 6**）事件的 payload 字节，解析 TCP 头，
> 产出 `tcp.segment` 事件与可选的 `tcp.flow` 流汇总事件——本身**没有波形
> 输入**（纯事件消费者，ADR-027：`binding.upstream="ipv4"`，锁定前必须先
> 在**同一源**上锁定 ipv4）。字节层往返测试见
> `tests/property/test_tcpip_roundtrip.py`；全链路（图路径）见
> `tests/integration/test_tcpip_chain.py`。
>
> **诚实不支持**：流重组（字节流按序拼接/乱序重排）不做——`tcp.flow` 只
> 做逐段统计汇总；TCP 选项（MSS/SACK/WScale/时间戳…）**只记
> `options_len` 不逐项解析**；SYN cookie / 拥塞语义解读不做。

## 信号模型

本协议没有自己的物理信号：**上游事件流就是输入**。上游契约（仅依赖事件
字段，跨协议私有导入禁止）：

| 上游事件字段 | 用途 |
|---|---|
| `kind == "ipv4.packet"` | 只消费包事件（其他 kind 静默丢弃） |
| `protocol == 6` | 协议号分路：UDP(17)/ICMP(1) 等不归本协议 |
| `src` / `dst` | 伪头校验和的地址输入（点分十进制字符串） |
| `payload` | 被解析的数据本体（一个 IPv4 包承载一个 TCP 段） |
| `t_start / t_end` | 时间戳原样继承 |

段头结构（大端）：sport(2)/dport(2)/seq(4)/ack(4)/data_offset+保留(1)/
flags(1)/window(2)/checksum(2)/urgent(2)/可选选项/payload。校验和覆盖
**伪头**（src+dst+零字节+协议号+段长）与整个段。

## 编码器（encode.py）

`encode_tcp(segments, *, src, dst) -> bytes | list[bytes]`：段描述 → 段
字节串；list 输入 → 逐段 `list[bytes]`（组包由 `encode_ipv4` 负责）。

- dict 必需键 `sport / dport`；可选 `seq=0 / ack=0 / flags=""（可读串如
  "SA"/"PA"，或整型位集）/ window=65535 / urgent=0 / options=b""（4 的
  倍数、≤40B）/ payload=b"" / checksum_error=False`。
- `src` / `dst` 为该批段共用的伪头地址（单向批量；反向段再调一次）。
- **错误注入**：`checksum_error` → `tcp_checksum`；配置错误（端口越界、
  options 非 4 倍数、未知标志字符）ValueError fail fast。

## 解码器（decode.py）

纯事件变换：逐个上游 `ipv4.packet` → 0/1 个 `tcp.segment`；t_start/t_end
继承上游包事件。

1. **分路**：kind ≠ `ipv4.packet` 或 protocol ≠ 6 → 静默丢弃（ADR-027
   分路语义；ICMP/UDP 等由各自协议或仅 ipv4 层消费）。
2. **头解析**：< 20B → `truncated`（字段保持缺省）；data_offset < 5 →
   `length`；头长越出实收 → `truncated`。
3. **校验和**：伪头（上游事件 src/dst + 协议号 6 + 段长）+ 全段反码和
   ≠ 0xFFFF → `errors=["tcp_checksum"]`，字段照常解出、解码不中断；
   上游未提供地址或结构不可信 → `checksum_ok=None`（不臆测）。
4. **选项**：只记 `options_len`，payload 从 data_offset×4 起。
5. **流汇总**（`flows=True` 缺省开启）：按 (src,sport,dst,dport) **方向**
   四元组聚合出 `tcp.flow`——段数、payload 字节总数、SYN/FIN/RST 是否
   出现过、seq 回退（小于流内已见最大 seq = 疑似重传/乱序）计数；
   t_start/t_end = 流首段/末段时间。`flows=False` 关闭（只出 segment）。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `flows` | `True` | 是否输出 `tcp.flow` 流汇总事件（见上）；`ipv4_source` 为会话级上游消歧参数（同源多把 ipv4 锁时指定 `源|实例名`，唯一时可省） |

## 事件

`tcp.segment`（单类多 kind，can 先例；`tcp.flow` 用 `TcpFlowEvent` 载体）：

| 字段 | 含义 |
|---|---|
| `sport` / `dport` | 源/目的端口 |
| `seq` / `ack` | 序号 / 确认号（u32） |
| `flags` | 标志位集（FIN/SYN/RST/PSH/ACK/URG/ECE/CWR；byte12 的 NS/保留位不解析，README 声明） |
| `window` / `urgent` | 接收窗口 / 紧急指针 |
| `checksum` / `checksum_ok` | 校验和字段原值 / 伪头校验结果（None=未校验） |
| `data_offset` / `options_len` | 数据偏移（32 位字）/ 选项字节数（不逐项解析） |
| `payload` | 应用层字节 |

`tcp.flow`：`src/sport/dst/dport`（方向四元组）、`segments`（段数）、
`bytes_total`（payload 字节总数）、`retransmits`（seq 回退段数）、
`syn/fin/rst`（出现过与否）。

错误码表：`tcp_checksum`（伪头校验和不符）/ `truncated`（头不完整或头长
越出实收）/ `length`（data_offset < 5）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`tcp.segment`→`TCP 段`、`tcp.flow`→`TCP 流`；内容列 = label
  （段 `1234 > 443 [PA] seq=… ack=… win=… [NB]`，附 payload 前 16 字节
  ASCII；流 `src:sport > dst:dport n=N NB [RT=N]`）。
- CSV 专有列（并集内独特，`tcp_` 前缀）：`tcp_endpoints`（流事件专用）、
  `tcp_sport`、`tcp_dport`、`tcp_seq`、`tcp_ackn`、`tcp_flags`、`tcp_win`、
  `tcp_data_hex`。
- 时序图 span：参与（默认）；run_decode 摘要 preview：`tcp.segment`、
  `tcp.flow`。
- payload 提取器（ADR-016）注册于 family `tcp`——应用层字段规格的挂载点。
