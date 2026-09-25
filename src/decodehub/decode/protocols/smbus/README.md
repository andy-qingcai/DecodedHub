# SMBus 协议模块（`decode.py` / `encode.py`）

> SMBus 2.0（System Management Bus，PMBus 的基座）常用命令子集，以 **ADR-027
> 分层链**实现：`smbus_decode` 是**纯事件消费者**（`in: events`，无通道角色），
> 消费上游 i2c 解码节点的 `i2c.transfer` 汇总事件，重构 SMBus 事务语义。
> 往返测试对：`tests/property/test_smbus_roundtrip.py`（属性层，矩阵 SMB1）与
> `tests/integration/test_smbus_chain.py`（图路径 lock i2c → lock smbus，SMB2/SMB3）。
>
> **诚实不支持**（README「事件」小节成表）：Quick（无数据字节的地址探测）、
> 10-bit i2c 地址（SMBus 2.0 仅 7-bit）、Block Process Call、Host Notify/
> SMBus Alert、ARP/3.0 动态地址——这些形状落不到本解码器的操作词表时一律
> `op=None` + `errors=["unsupported"]`，不臆测解析。

## 信号模型

本协议**不接触波形**：SMBus 2.0 复用 I2C 物理层与时序（100 kHz 上限、
35 ms 超时、电压/上拉规范差异不影响字节流语义），信号模型即上游 `protocols/i2c`
的模型（START/Sr/STOP、9 位 ACK 槽、时钟拉伸免疫）。分层边界上的信息契约是
`i2c.transfer` 事件的字节级摘要：`address / read / data_bytes / acks`。

**关键假设（上游事件粒度的信息边界）**：

- **A1 组合事务合并**：i2c 解码端把「写 phase + 重复 START 读 phase」合并为
  **同一** `i2c.transfer`（START..STOP 语义，方向取最后一次 START），两 phase
  的字节拼接在 `data_bytes` 里且**边界不在事件中**。本解码器按总长 + 字节语法
  确定性归类（下表），读方向 `n==5` 的 Process Call 与 block read（count=3）
  形状共存——固定形状优先，`pec=off` 时 block(count=3) 归类为 Process Call；
  **`pec=on/auto` 时 PEC 覆盖校验充当形状判别器**（逐候选算 CRC，通过者
  胜出——两者的覆盖字节布局不同，可判别），带 PEC 总线上可唯一还原。
  **count=1 的 block 操作原理性不可解**：与 word（低字节=0x01）线上字节全同
  （含 PEC 覆盖，布局一致），被动解码恒按 word 归类，合成端（encode.py）
  对 count=1 直接 ValueError。真实总线还可从 command 码消歧，被动字节流不能。
- **A2 PEC 只基于事件内字节**：PEC 覆盖按规范从**地址字节**起
  （写 `addr<<1`、读 `addr<<1|1`），地址字节由 `address`+`read` 重构——线上
  级细节（逐位 ACK 时刻、时钟拉伸）不参与。
- **A3 方向即 op 的一半**：`read=True` 的传输按组合事务解读（`n==1` 纯读
  Receive Byte 除外）；SMBus 读操作恒为「写 command + Sr + 读数据」。
- **A4 acks 透传**：任一字节 NACK → 上游 transfer `errors` 已含 `nack`，
  本层原样透传，不重判。

操作词表与归类规则（`n` = `len(data_bytes)`，`d` = `data_bytes`）：

| op | SMBus 名称 | 线上形状（合并后） | 归类条件 |
|---|---|---|---|
| `send_byte` | Send Byte（Byte Write） | W `[cmd]` | 写，n==1 |
| `write_byte` | Write Byte（Byte Data 写） | W `[cmd, val]` | 写，n==2 |
| `write_word` | Write Word | W `[cmd, lo, hi]` | 写，n==3 |
| `block_write` | Block Write | W `[cmd, N, b0..b(N-1)]` | 写，n≥4 且 `d[1]==n-2`，1≤N≤32 |
| `receive_byte` | Receive Byte（Byte Read） | R `[val]` | 读，n==1（无 command） |
| `read_byte` | Read Byte（Byte Data 读） | R(合并) `[cmd, val]` | 读，n==2 |
| `read_word` | Read Word | R(合并) `[cmd, lo, hi]` | 读，n==3 |
| `process_call` | Process Call | R(合并) `[cmd, 写lo, 写hi, 读lo, 读hi]` | 读，n==5 |
| `block_read` | Block Read | R(合并) `[cmd, N, b0..b(N-1)]` | 读，n≥4 且 `d[1]==n-2`，2≤N≤32 |

其余形状 → `op=None` + `errors=["unsupported"]`；block 语法命中但
N>32 → `errors=["block_len"]`（SMBus 2.0 block 上限 32 字节）。

## 编码器（encode.py）

`encode_smbus(transactions, *, pec=True) -> list[dict]`：**不产波形**，产出
i2c 事务结构列表，喂给公开 API `protocols.i2c.encode.encode_i2c` 合成
SCL/SDA 波形（分层链往返的编码方向）。

- 每项 `{"op", "addr", "command", "data", "final_nack"?}`；`data` 为**数据
  载荷**（不含 command/count/PEC），线上序（word 低字节在前、process_call
  `[写lo,写hi,读lo,读hi]`、block 为 count 后 N 字节）。
- 组合操作产生两个 i2c 事务，前者 `repeat_next=True`（Sr 连接两 phase）。
- PEC（`pec=True`）按 SMBus 2.0 §8 追加到事务**末 phase 末字节**，覆盖 =
  `pec.py:pec_coverage(addr, op, command, data)`（写地址字节 + command +
  读方向插读地址字节 + 载荷；block 含 count 字节）。
- 配置错误（未知 op、载荷长度、block>32）→ `ValueError`，fail fast。
  错误注入请直接手工构造 i2c 事务结构（测试先例：PEC 翻转、count=33）。

## 解码器（decode.py）

纯事件消费者，逐 `i2c.transfer` 归类（ADR-004：错误是字段不是异常，单笔
缺陷不中断后续事务）：

1. **过滤**：只消费上游前缀 `i2c.*` 中的 `i2c.transfer`（细粒度 start/addr/
   data 事件丢弃）；上游 errors（`nack`/`truncated`/`no-address`）透传。
2. **早退**：`truncated`/`no-address` → 语义不可判定，字节照实呈现
   （`command=d[0]`、`data=d[1:]`、`op=None`）；`is_10bit` → `unsupported`。
3. **归类**：按上表字节语法；`pec=off` 直接采用（`pec_ok=None`）。
4. **PEC**（`pec.py` 与编码端同一实现）：
   - `on`：强制按「末字节 = PEC」解读（剥离后逐候选归类 + CRC-8 覆盖校验，
     通过的候选即最终形状）；全部不符 → `errors=["pec"]`、`pec_ok=False`
     （载荷已剥离 PEC 字节）。
   - `auto`（缺省）：先按带 PEC 解读，CRC 通过 → `pec_ok=True`（并按该候选
     定形状）；否则按无 PEC 归类（`pec_ok=None`；无 PEC 业务流量零误报，
     CRC 碰撞概率 1/256）；两种解读均不可归类 → `errors=["pec"]`（最可能是
     「声称带 PEC 但校验不符」，README A7）。
   - 注意 auto 的固有边界：PEC 存在但损坏时，若「无 PEC 解读」恰好落进
     另一合法形状（如 block read count 巧合），会被静默归类且不报 pec——
     确定性判定请用 `on`。
5. **事件**：每笔传输一条 `smbus.transaction`（时间戳沿用上游 transfer），
   `ann_class` 有错误时为 `err`。

## 参数

| 参数 | 缺省 | 说明 |
|---|---|---|
| `pec` | `auto` | PEC 处理：`auto` 逐事务探测 / `on` 强制带 PEC / `off` 不解析 |

工具级参数 `i2c_source`（同源多把 i2c 锁时指定 `源|实例名`，唯一时可省）
由引擎按 ADR-027 自动注入参数白名单与能力目录。

## 事件

`smbus.transaction`（单类多 kind，can/ethernet 先例）：

| 字段 | 含义 |
|---|---|
| `op` | 操作名（上表词表）；不可归类时 None |
| `addr` | 7-bit 从机地址（SMBus 2.0 仅 7-bit） |
| `command` | 首字节命令码；`receive_byte` 无 command（None） |
| `data` | 数据载荷字节（线上序；不含 command/count/PEC；payload 提取源） |
| `pec_ok` | True=PEC 存在且校验通过；False=按 PEC 解读但不符；None=无 PEC/off/未判定 |

错误码表：`pec`（PEC 校验不符 / 两种解读均不可归类）/ `block_len`
（block 声明 N>32）/ `unsupported`（形状不在操作词表：Quick、10-bit、
Block Process Call 等）/ `nack` `truncated` `no-address`（上游透传）。

## 呈现约定（ADR-013，present.py 注册）

- 表格类型名：`smbus.transaction`→`SMBus·事务`；内容列 = label
  （`op @0xaddr cmd=0x.. [HEX…] PEC`，载荷 ≤16 字节附 ASCII 摘要）。
- CSV 专有列（并集内独特，全部 `smbus_` 前缀防撞车）：`smbus_op`、
  `smbus_addr`、`smbus_cmd`、`smbus_pec`（OK/BAD/空）、`smbus_data_hex`
  （前 16 字节 + `…+NB` 摘要）。
- 时序图 span：参与（`plot_family=true`，时间戳 = 上游 transfer 区间）；
  run_decode 摘要 preview：`smbus.transaction`。
- payload 提取器（ADR-016）注册于 family `smbus`（提取 `data` 字段字节）。
