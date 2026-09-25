# UDP 协议模块（`decode.py` / `encode.py`）

> UDP（RFC 768）**分层链解码**：消费同源 `ipv4` 锁解出的 `ipv4.packet`
> （**仅 protocol == 17**）事件的 payload 字节，解析 UDP 头，产出
> `udp.datagram` 事件——本身**没有波形输入**（纯事件消费者，ADR-027：
> `binding.upstream="ipv4"`，锁定前必须先在**同一源**上锁定 ipv4）。
> 字节层往返测试见 `tests/property/test_tcpip_roundtrip.py`；全链路
> （图路径）见 `tests/integration/test_tcpip_chain.py`。
>
> **诚实不支持**：不做端口级应用协议识别（DNS/DHCP 等留给字段规格引擎
> 按 payload 二次切分）；IPv6 上的 UDP 不在本链范围（上游是 ipv4）。

## 信号模型

本协议没有自己的物理信号：**上游事件流就是输入**。上游契约（仅依赖事件
字段，跨协议私有导入禁止）：

| 上游事件字段 | 用途 |
|---|---|
| `kind == "ipv4.packet"` | 只消费包事件（其他 kind 静默丢弃） |
| `protocol == 17` | 协议号分路：TCP(6)/ICMP(1) 等不归本协议 |
| `src` / `dst` | 伪头校验和的地址输入（点分十进制字符串） |
| `payload` | 被解析的数据本体（一个 IPv4 包承载一个 UDP 数据报） |
| `t_start / t_end` | 时间戳原样继承 |

数据报结构（大端）：sport(2)/dport(2)/length(2，含 8 字节头)/checksum(2)/
payload。校验和可选（**0x0000 = 发送方未计算**），覆盖伪头（src+dst+零
字节+协议号 17+数据报长）与整个数据报；伪头校验和按 RFC 768 禁用
0x0000 值（全 0 结果回写 0xFFFF）。

## 编码器（encode.py）

`encode_udp(datagrams, *, src, dst) -> bytes | list[bytes]`：数据报描述 →
字节串；list 输入 → 逐报 `list[bytes]`（组包由 `encode_ipv4` 负责）。

- dict 必需键 `sport / dport`；可选 `payload=b"" / checksum_zero=False /
  checksum_error=False / length_delta=0`。
- **错误注入**：`checksum_zero`（写 0x0000，解码端不校验）、
  `checksum_error`（坏校验和 → `udp_checksum`）、`length_delta`
  （坏长度声明 → 解码端 `length`）。配置错误（端口越界）ValueError fail fast。

## 解码器（decode.py）

纯事件变换：逐个上游 `ipv4.packet` → 0/1 个 `udp.datagram`；t_start/t_end
继承上游包事件。

1. **分路**：kind ≠ `ipv4.packet` 或 protocol ≠ 17 → 静默丢弃（ADR-027
   分路语义）。
2. **头解析**：< 8B → `truncated`（字段保持缺省）。
3. **长度语义**：声明 length < 8 + 实收 → 尾随字节按上游（以太网/IP）填充
   剔除并记 `padded`（**非错误**，最小帧填充是常态）；声明 > 8 + 实收 →
   `errors=["length"]`（截断/坏长度字段，payload 携带全部实收字节）；
   声明 < 头长 → `errors=["length"]`。
4. **校验和**：0x0000 → 发送方未计算，**不校验**（`checksum_ok=None`，
   无错误）；非零按**实际收到字节**（伪头含协议号 17）重算 ≠ 0 →
   `errors=["udp_checksum"]`，字段照常解出、解码不中断；上游未提供地址
   → `checksum_ok=None`（不臆测）。

**长度语义注记**：校验和按实际收到字节而非声明长度验证——声明小于实收
（填充）不报错，不让"尾随填充"臆测成协议缺陷；正常路径（IP total_len
裁剪后）声明与实收恒一致。注意**长度值参与伪头**：长度字段被破坏的报文
会连带 `udp_checksum` 判负（两个错误同时出现）——与真实收端行为一致，
非解码器缺陷。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| （无节点参数） | — | 解码语义由协议固定；`ipv4_source` 为会话级上游消歧参数（同源多把 ipv4 锁时指定 `源|实例名`，唯一时可省，ADR-027 自动纳入参数白名单） |

## 事件

`udp.datagram`（单类单 kind，can 先例）：

| 字段 | 含义 |
|---|---|
| `sport` / `dport` | 源/目的端口 |
| `length` | 头部声明的数据报总长（含 8 字节头） |
| `checksum` / `checksum_ok` | 校验和字段原值（0x0000=未计算）/ 校验结果（None=未计算或未校验） |
| `payload` | 数据字节（按声明长度裁剪；声明外填充已剔除并记 `padded`） |
| `padded` | 发生了声明之外的填充剔除 |

错误码表：`udp_checksum`（非零校验和且不符）/ `length`（声明总长 < 头长，
或越出实收）/ `truncated`（固定头不完整）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`udp.datagram`→`UDP 数据报`；内容列 = label
  （`53 > 5353 len=42 csum=none [NB]`，附 payload 前 16 字节 ASCII）。
- CSV 专有列（并集内独特，`udp_` 前缀）：`udp_sport`、`udp_dport`、
  `udp_len`、`udp_csum`、`udp_data_hex`。
- 时序图 span：参与（默认）；run_decode 摘要 preview：`udp.datagram`。
- payload 提取器（ADR-016）注册于 family `udp`——应用层字段规格的挂载点。
