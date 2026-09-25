# IPv4 协议模块（`decode.py` / `encode.py`）

> IPv4（RFC 791）**分层链解码**：消费同源 `ethernet` 锁解出的
> `ethernet.frame`（EtherType == 0x0800）事件的 payload 字节，解析 IP 头，
> 产出 `ipv4.packet` 事件（携带传输层 payload 字节）——本身**没有波形输入**
> （纯事件消费者，ADR-027：`binding.upstream="ethernet"`，锁定前必须先在
> **同一源**上锁定 ethernet）。字节层往返测试见
> `tests/property/test_tcpip_roundtrip.py`；全链路（图路径）见
> `tests/integration/test_tcpip_chain.py`。
>
> **诚实不支持**：IP 分片**只如实报告、不重组**（MF/frag_offset 字段照实
> 发出；重组需跨包缓存，违背节点纯函数约束，ADR-002）；IP 选项**只记
> `options_len` 不逐项解析**（源路由/时间戳等项按载荷透明携带）；IPv6、
> 隧道嵌套（ip-in-ip 递归解析）不支持——version ≠ 4 一律
> `unsupported_version` 报错不臆测。

## 信号模型

本协议没有自己的物理信号：**上游事件流就是输入**。上游契约（仅依赖事件
字段，跨协议私有导入禁止）：

| 上游事件字段 | 用途 |
|---|---|
| `kind == "ethernet.frame"` | 只消费帧事件（其他 kind 静默丢弃） |
| `ethertype == 0x0800` | EtherType 分路：ARP(0x0806)/IPv6(0x86DD) 等非 IPv4 帧不归本协议 |
| `payload` | 被解析的数据本体（一个以太网帧承载一个 IPv4 包） |
| `t_start / t_end` | 时间戳原样继承（帧即包的线上时间） |

包头结构（大端）：version/IHL(1)、DSCP/ECN(1)、Total Length(2)、
Identification(2)、Flags+Fragment Offset(2)、TTL(1)、Protocol(1)、Header
Checksum(2)、src(4)、dst(4)、可选 IHL−5 个 4 字节选项，随后为传输层
payload。头校验和 = 头域（含选项）16 位字反码和取反。

## 编码器（encode.py）

`encode_ipv4(packets) -> bytes | list[bytes]`：单包描述（dict 或 4 元组
`(src, dst, protocol, payload)`）→ 包字节串；list 输入 → 逐包 `list[bytes]`
（一包一段——一个以太网帧承载一包，组帧由 `encode_ethernet` 负责）。

- dict 可选键：`ident=0 / ttl=64 / dscp=0 / ecn=0 / df=False / mf=False /
  frag_offset=0（字节，须 8 的倍数）/ options=b""（须 4 的倍数、≤40B）/
  checksum_error=False / total_len=None`。
- **错误注入参数**：`checksum_error`（坏头校验和 → `ip_checksum`）、
  `mf`/`frag_offset`（分片标记）、`protocol=1`（未分路协议号，如 ICMP）、
  `total_len` 覆盖（声明 > 实收 → `truncated`；声明 < 实收 → 填充剔除
  `padded`）。配置错误（点分地址非法、options 非 4 倍数）ValueError fail fast。

## 解码器（decode.py）

纯事件变换（无波形、无重采样问题）：逐个上游 `ethernet.frame` → 0/1 个
`ipv4.packet`。t_start/t_end 继承上游帧。

1. **分路**：kind ≠ `ethernet.frame` 或 ethertype ≠ 0x0800 → 静默丢弃
   （ADR-027 分路语义：链式节点只消费匹配自己的上游事件，其余丢弃）。
2. **头解析**：< 20B → `truncated`（字段保持缺省，不臆测）；version ≠ 4 →
   `unsupported_version`，负载原样携带；IHL < 5 → `length`；头长越出实收 →
   `truncated`。
3. **校验和**：头域反码和 ≠ 0xFFFF → `errors=["ip_checksum"]`，字段照常
   解出、解码不中断（ADR-004）；结构不可信（短包/坏 IHL）时 `checksum_ok=None`。
4. **长度语义**：total_len 声明之外的尾随字节 = 以太网填充，剔除并记
   `padded`；声明 > 实收 → `truncated`（payload 携带全部实收字节）；声明
   < 头长 → `length`。
5. **分片**：MF/frag_offset 原样进事件字段（`df`/`mf`/`frag_offset`），
   **不重组**；非首片的 payload 不是传输层头，下游 tcp/udp 按 protocol 号
   分路后可能报 `truncated`——属诚实行为，见各 README。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| （无节点参数） | — | 解码语义由协议固定；`ethernet_source` 为会话级上游消歧参数（同源多把 ethernet 锁时指定 `源|实例名`，唯一时可省，ADR-027 自动纳入参数白名单） |

## 事件

`ipv4.packet`（单类多 kind，can 先例）：

| 字段 | 含义 |
|---|---|
| `version` / `ihl` | 版本号（≠4 → `unsupported_version`）/ 头长（32 位字） |
| `dscp` / `ecn` | 服务标记字节的高低 6 位 / 低 2 位 |
| `total_len` | 头部声明的总长（字节） |
| `ident` | 分片标识原样报告 |
| `df` / `mf` / `frag_offset` | 不分片 / 还有分片 / 分片偏移（字节；如实报告不重组） |
| `ttl` / `protocol` | 生存时间 / 上层协议号（6=TCP、17=UDP；其他号只在本层可见） |
| `checksum` / `checksum_ok` | 校验和字段原值 / 校验结果（None=结构不可信未校验） |
| `src` / `dst` | 点分十进制字符串 |
| `options_len` | 选项字节数（不逐项解析） |
| `payload` | 传输层字节（按 total_len 裁剪；声明外填充已剔除并记 `padded`） |
| `padded` | 发生了 total_len 之外的填充剔除 |

错误码表：`unsupported_version`（version ≠ 4）/ `ip_checksum`（头校验和不
符）/ `truncated`（头或总长越出实收）/ `length`（IHL < 5 或 total_len < 头长）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`ipv4.packet`→`IPv4 包`；内容列 = label
  （`src > dst proto=N len=N [DF,MF+off] [opt=N] [NB]`）。
- CSV 专有列（并集内独特，`ip_` 前缀）：`ip_version`、`ip_src`、`ip_dst`、
  `ip_proto`、`ip_ttl`、`ip_id`、`ip_len`、`ip_frag`、`ip_data_hex`
  （前 16 字节十六进制 + `…+NB` 摘要）。
- 时序图 span：参与（默认）；run_decode 摘要 preview：`ipv4.packet`。
- payload 提取器（ADR-016）注册于 family `ipv4`——下游分层链
  （tcp/udp）与字段规格引擎的挂载点。
