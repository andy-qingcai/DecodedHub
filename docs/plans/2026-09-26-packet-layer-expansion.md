# 报文层协议扩展 · 多 Agent 统筹实施计划（2026-09-26，避让版 r2）

> **执行方式：** 本计划由统筹者（orchestrator）派发多个子 agent 并行执行；每个子 agent
> 在**独立 git worktree** 内工作（用户硬性要求）。各 agent 只读「全局约束」+
> 「自己的任务简报」两节即可，其余章节是统筹者的编排信息。

**Goal:** 用报文层协议场景（Ethernet / ARINC 429 / TCP-IP 分层链 / SMBus 分层链）验证
DecodeHub 解码引擎的设计成熟度：能否覆盖绝大多数报文协议形状、架构是否保持清晰；
凡引擎 hold 不住之处，**优先优化引擎**，最终要求所有报文都能经引擎解析出来。

**Architecture:** 全部新协议走 ADR-026「一协议一目录」插件路径；TCP/IP 与 SMBus 需要的
「协议消费另一协议事件」分层链能力是**已知引擎缺口**（`build_lock_graph` 仅有
digital / sliced / analog_direct / fan-in 四种图形状），由独立的核心升级任务先行补齐
（ADR-027），两个链式协议任务再在其上构建，同时验证该机制的**通用性**（两条不同
上游链：ethernet→ipv4→tcp/udp 与 i2c→smbus）。

**Tech Stack:** Python ≥3.11 · numpy/scipy · pytest（属性/往返测试）· matplotlib（render）。

**Spec:** docs/44-decode-authoring-guide.md（逐件契约）· docs/41-decode.md（图引擎与事件
模型）· docs/43-field-spec-guide.md（payload 字段规格）· docs/adr/ADR-026 · ADR-012 ·
ADR-014 · ADR-016 · ADR-004（错误即事件字段）· ADR-005（跳变驱动）。

## Global Constraints（每个子 agent 都必须遵守）

- **工作目录**：只在分配给自己的 worktree 内改动文件；`git add/commit` 也在该 worktree。
  绝对路径见各任务简报。**禁止触碰其他 worktree**（仓库里还有多个并行会话的
  worktree：feat-lin / feat-mdio / feat-onewire / feat-sent / feat-usb11 / feat-ws2812，
  同样一概不碰）。
- **测试命令**（共享 venv 已验证，conftest 会把本 worktree 的 `src/` 插到 sys.path 最前）：
  ```bash
  cd <你的worktree> && /Users/andylos/mcp_gen/decoded_all_in_one/.venv/bin/python -m pytest
  ```
  **禁止 `pip install` / 改动 `.venv` / 增删 pyproject 依赖**。
- **协议 agent 的零侵入约束（ADR-026）**：只允许新增/修改——
  1. `src/decodehub/decode/protocols/<你的协议>/`（本目录即全部）；
  2. `tests/property/test_<proto>_roundtrip.py`（及确需的 `tests/integration/test_<proto>*.py`）；
  3. `docs/60-testing.md` 往返矩阵**末尾**追加一行（减少合并冲突）；
  4. `CHANGELOG.md` 顶部 Unreleased 段加一行；
  5. `docs/assessments/2026-09-26-<proto>-parser-fit.md`（解析器适配度报告，见 §1.4）。
  **禁止**改动 `src/decodehub/decode/` 下引擎文件（graph/bindings/contracts/nodes/…）
  与任何**既有**协议目录、render/、app/、mcp_server/。
- **引擎不足时的处理协议**（重要）：在协议目录内用最小 workaround 实现解码；同时在
  适配度报告里写清「现象 → 根因 → 建议的引擎级改动（含 API 草案）」。**不许自行改引擎**
  （多 agent 并行，引擎改动由统筹者统一裁决）；**链式协议 agent（E/F）发现引擎机制缺陷
  时同样只报告不改引擎**，统筹者会派发引擎修复。
- **命名铁律**：目录名 = 协议名 = `PLUGIN.protocol` = `binding.protocol` =
  `present.protocol` = payload 注册的 `family` = kind 前缀。事件 kind 一律
  `<proto>.<名>`；解码错误是事件 `errors` 字段而非异常（ADR-004）；解码算法跳变驱动、
  不重采样（ADR-005）；节点纯函数（ADR-002）；`PARAMS` 每项必附 `doc`。
- **必备件**：`__init__.py`（PLUGIN + 导入顺序 decode→binding→present→payload→encode）、
  decode.py、events.py、encode.py、binding.py、present.py、README.md（六小节）、
  payload.py（按需）。`tests/unit/test_plugin_contracts.py` 必须过。
- **诚实不支持**：超出范围的能力显式发 unsupported/告警事件或在 README 声明，
  不得臆测解析（i3c 先例）。
- **提交规范**：小步提交，`feat(decode): …` / `test(decode): …` / `docs(decode): …`。
- **完工自检**（对照 docs/44 §5 验收清单）：`pytest` 全绿；`python -c "import decodehub.decode"`
  无启动期错误；`capabilities.protocol_catalog()` 出现新协议；事件 `to_dict()` 过 schema。
- **最终汇报**：返回——做了什么、测试结果（真实数字）、命中了哪些引擎缺口、提交了哪些
  commit（hash + message）。

---

## 1. 背景与选型

### 1.1 现状（main @ fec2d9a）

已有 13 个协议插件：uart / i2c / spi / i3c / avsbus / uplink / downlink / swd / jtag /
can(含 FD) / i2s / sdio / emmc。基线测试 **556 passed, 7 skipped**。
解码引擎四类图形状：digital / sliced / analog_direct / fan-in（锚定扇入）。
事件粒度双轨先例：i2c（细粒度 + transfer 汇总）；payload 提取先例：can/uart/spi 等。

### 1.2 并行会话避让（重要）

仓库中已存在**其他会话**创建的 6 个 worktree（基于旧 main f6d7f31，与本章任务无关，
一律不碰）：`feat-lin-decoder` / `feat-mdio-decoder` / `feat-onewire-decoder` /
`feat-sent-decoder` / `feat-usb11-decoder` / `feat-ws2812-decoder`。

据此本轮选题**排除**：USB（LS/FS）、MDIO、LIN、1-Wire、SENT、WS2812——
避免与并行开发撞车。

### 1.3 本轮任务与 worktree 布局（全部基于 main）

| worktree（`.worktrees/` 下） | 分支 | 基于 | 任务 |
|---|---|---|---|
| `core-layered-decode` | `core/layered-decode` | main | D 引擎分层链（先行） |
| `feat-ethernet-decoder` | `feat/ethernet-decoder` | main | B Ethernet 10BASE-T |
| `feat-arinc429-decoder` | `feat/arinc429-decoder` | main | C ARINC 429 |
| `feat-tcpip-decode` | `feat/tcpip-decode` | main（并入 D+B 后创建） | E IPv4/TCP/UDP 链 |
| `feat-smbus-decode` | `feat/smbus-decode` | main（并入 D 后创建） | F SMBus over I2C 链 |

选型理由：B 是无时钟双相线码（新轴）+ FCS + 字节 payload 提取；C 是 **gap 定界、无同步
字**的固定字长报文（又一个新轴：帧边界靠静默间隔而非前导码）；D 补齐分层链引擎缺口；
E/F 在 D 上构建**两条互不相同上游**的链，正面检验分层机制的通用性与架构清晰度。

**合并顺序（统筹者执行）**：D → B → {E ∥ F 并行开发} → 依次合并 E、F；
`docs/60-testing.md` 矩阵行与 `CHANGELOG.md` 的文本冲突由统筹者逐个裁决，
每步合并后在 main 跑全量 pytest。

### 1.4 适配度报告（每个 agent 必交）

`docs/assessments/2026-09-26-<任务名>-parser-fit.md`，用中文，结构：
1. 场景与协议形状一句话；2. 用到的引擎能力清单（逐项：绑定/图形状/事件/payload/呈现）；
3. **引擎缺口**（现象、根因分析、临时 workaround、建议引擎改动与 API 草案；无则写「无」）；
4. 架构清晰度评价（目录契约是否够用、文档是否自足、哪里卡壳）；5. 测试结果摘要。

---

## 2. 任务简报

### 任务 B：Ethernet 10BASE-T 解码器（`protocols/ethernet`）

**worktree**: `/Users/andylos/mcp_gen/decoded_all_in_one/.worktrees/feat-ethernet-decoder`
（分支 `feat/ethernet-decoder`）

**范围**：从 TD+/TD− 数字差分对被动解码 10BASE-T Manchester 编码的 MAC 帧。
100BASE-TX（4B/5B+MLT-3）README 声明 unsupported。

物理层：
- Manchester 双相解码（**新线码轴**）：每位中间必有跳变；跳变方向定义位值——采用
  IEEE 802.3 惯例并**在 README 写明所选约定**（编码器/解码器自洽即可，往返测试兜底）。
- 前导码 7×0x55 + SFD 0xD5 定界；帧间最小间隔 96 bit（IFG，可作帧边界恢复点）。

MAC 帧解析（`ethernet.frame` 事件）：
- dst(6)/src(6)/Type-or-Length(2)：≥0x0600 → EtherType（0x0800 IPv4、0x0806 ARP、
  0x8100 VLAN 单 tag 透传并标记字段）；≤1500 → 长度 + LLC（标记 `llc: bool`）。
- payload 46..1500（不足 46 的填充诚实记录 `padded: bool`）；FCS-4 = CRC-32 校验
  （`errors=["fcs"]`）。
- 异常帧：runt（<64B）、giant/oversize、对齐错（非整字节）→ errors 字段，解码不中断。

**payload 提取是硬要求**：frame 事件携带 payload 字节；`payload.py` 注册提取器
（ADR-016）——这是后续 TCP/IP 分层链的挂载点（上游）。

参数：`tdp`、`tdm` 角色；`speed=10m`（enum，仅 10m，doc 说明其余 unsupported）。

encode.py：`encode_ethernet(frames, *, ifg_bits=96, preamble_bits=56, jitter_ui=0,
fcs_error_at=None, runt_at=None) -> DigitalWave(tdp,tdm)`；frames 元素
(dst_mac, src_mac, ethertype_or_len, payload_bytes)，MAC 用 int 或 6 字节。

测试：往返矩阵（随机 payload 46..1500 × 多帧连续 × MAC 广播/组播）；FCS 错误检出；
runt/giant/对齐错误；IFG 扰动；preamble 缺损同步恢复。参考：`protocols/can`
（CRC 与帧恢复）+ `protocols/i2s`（双通道差分取样惯例）。

### 任务 C：ARINC 429 解码器（`protocols/a429`）

**worktree**: `/Users/andylos/mcp_gen/decoded_all_in_one/.worktrees/feat-arinc429-decoder`
（分支 `feat/arinc429-decoder`；目录名/协议名/kind 前缀统一用 `a429`，呈现中文名
"ARINC 429"）

**范围**：航空电子 ARINC 429 总线（差分双极性 RZ 三态，32 位定长字，**无同步字、
靠字间隔 gap 定界**）。单源单向广播（point-to-point），被动解码收发对即可。

物理层与定界：
- 差分双极性 RZ：每位前半 = HI（1）/ LO（0）/ NULL，后半恒 NULL；从两线差分恢复
  三态位流（a_pos/a_neg 两通道；同相为 1、反相为 0、双低为 NULL）。
- 位速率 100 kbps / 12.5 kbps 两档，`speed: auto/100k/12.5k`（auto 依位周期聚类仲裁，
  混两档时告警事件）。跳变驱动采样，位时钟锚定推进（uart 先例）。
- **gap 定界**：字间隔 ≥ `min_gap_bits`（默认 4）位时间即字边界；字内必须连续 32 位，
  位周期偏差超容差 → `errors=["gap_violation"]`；不足 32 位遇 gap → `truncated`。

字段解析（每字 `a429.word` 事件；或单类多 kind，CAN 先例，README 说明）：
- label：bit1–8，**线上位序与其余字段相反**（label 高位先传）——解码器必须处理该反转，
  并按 429 惯例以**八进制**呈现（如 `205o`）。
- SDI（bit9–10）、data（bit11–29 原始 19 位，`fmt: bnr/bcd/raw` 参数只影响呈现注释）、
  SSM（bit30–31）、P（bit32，**奇校验**：全字 1 的个数为奇；不符 → `errors=["parity"]`）。

参数：`apos`、`aneg` 角色；`speed`；`min_gap_bits: int=4`；`fmt: bnr/bcd/raw=bnr`。

encode.py：`encode_a429(words, *, speed="100k", min_gap_bits=4, jitter_ui=0,
drift_ppm=0, parity_error_at=None, gap_jitter_bits=0.0) -> DigitalWave(apos,aneg)`；
words 元素 (label, sdi, data, ssm)。

测试：往返矩阵（两档速率 × 随机 label/data × SDI/SSM 边界值）；gap 边界（恰 4 位 vs
3 位误判）；parity 错误检出且不中断；速率漂移/抖动容差；连续字流。无 payload 提取
需求可不建 payload.py（i3c/avsbus 先例）。参考：`protocols/uart`（锚定采样+帧恢复）、
`protocols/can`（位级 + 单类多 kind）、`protocols/i2s`（双通道差分）。

### 任务 D：引擎升级——分层解码链（`core/layered-decode`）

**worktree**: `/Users/andylos/mcp_gen/decoded_all_in_one/.worktrees/core-layered-decode`
（分支 `core/layered-decode`）
**本任务允许改引擎**（这正是「解析器 hold 不住优先优化解析器」的落实）：
`src/decodehub/decode/{bindings.py,graph.py,capabilities.py,presentation.py,events.py,
plugins.py}`、`src/decodehub/app/{services.py,session.py,config.py,profile.py,
runner.py,diffing.py}`、确需时 `render/`、`mcp_server/`；文档 `docs/adr/`、
`docs/41-decode.md`、`docs/44-decode-authoring-guide.md`、`docs/71-decodehub-toml-reference.md`、
`docs/30-architecture.md`（若枚举图形状处）。

**缺口（已确认）**：`build_lock_graph` 仅支持 digital / sliced / analog_direct /
fan-in 四种图形状。不存在「解码节点以**另一协议的事件流为主输入**」的分层链形状：
`INPUTS={"in": "events"}` 的节点无法经 `lock_protocol` 建图、无法注入上游事件。

**语义要求（设计自由度归你，ADR 定案）**：
1. 新绑定字段（建议名 `upstream: str | None`，与 `requires_sync` 扇入语义区分）声明
   「本协议消费 upstream 协议的事件」。节点 `INPUTS` 用既有端口类型 `events`（严格
   相等连边，graph 校验无需放宽）。
2. 锁定编排：链式协议锁定时，其上游协议必须已在**同一源**上锁定（清晰的 ProtocolLockError
   提示）；MCP `lock_protocol` / CLI / `decodehub.toml` / profile 四条路径都要通。
3. **新鲜度**：重锁上游参数后，下游链图不得静默过期——要么重建时重克隆上游子图，
   要么显式失效（报错要求重锁下游），ADR 择一并写明理由。
4. 序列化：profile / `decodehub.toml` 对链式锁可往返（`decodehub validate` 可校验链序）。
5. `graph_kind_for` 增加 `"chained"`（呈现/回写分派，禁止嗅探节点 id 的既有裁决不变）。
6. render：同一源上多族事件（如 ethernet.* + ipv4.*）的时序图、事件表、preview、
   CSV 导出必须可用（现有多族渲染路径若已天然支持，补测试证明即可）。
7. MCP 渐进式暴露（三阶段工具数）不得被链式锁定破坏；能力目录
   `capabilities.protocol_catalog()` 需呈现 upstream 依赖关系。
8. **通用性硬要求**：机制不得写死任何协议名（ipv4 之类只是使用方）；至少用两个
   **测试用合成协议**（在测试内直接 `register` 节点 + `register_binding`，不建协议
   目录）证明任意 events→events 协议都能链上。
9. 既有四种图形状与其全部测试保持不变；全量 pytest 绿。

**必交**：`docs/adr/ADR-027-layered-decode.md`（决策、语义、序列化、替代方案）；
引擎单测（建图/校验错误/新鲜度/序列化）；docs/41 §1 图形状表加行；docs/44 §0 决策表
与 §2.4 字段表加 `upstream` 行；适配度报告（本任务报告写「引擎为什么 hold 不住 +
改了什么 + 还剩什么」）。评估 SMBus 式第二条链（上游=i2c）在机制上是否可行（报告
论证即可，不实现）。

### 任务 E：TCP/IP 分层链（`protocols/ipv4` + `protocols/tcp` + `protocols/udp`）

**worktree**: `/Users/andylos/mcp_gen/decoded_all_in_one/.worktrees/feat-tcpip-decode`
（分支 `feat/tcpip-decode`；round-2，由统筹者在 D+B 并入 main 后创建并通知开工）

**范围**：在 ADR-027 链式机制上实现三个协议目录，构成
`ethernet → ipv4 → {tcp, udp}` 分层链（跨协议私有导入仍禁止；事件耦合只经事件字段）。

- **ipv4**（`ipv4_decode`，`in: events`，upstream=ethernet）：
  过滤 ethernet.frame 的 payload，解析 version/IHL（≠4 → `unsupported_version`）、
  DSCP/ECN、总长、ID、flags/frag offset（MF/分片**如实报告不重组**，README 声明）、
  TTL、协议号、头校验和（`errors=["ip_checksum"]`）、src/dst（点分字符串字段）。
  事件 `ipv4.packet` 携带 payload 字节 + protocol 字段；payload.py 注册。
  options 存在时如实记录 `options_len`（不逐项解析，README 声明）。
- **tcp**（`tcp_decode`，upstream=ipv4，仅消费 protocol=6）：
  sport/dport、seq/ack(u32)、flags（SYN/ACK/FIN/RST/PSH/URG 位集）、window、
  伪头校验和（`errors=["tcp_checksum"]`）、payload。事件 `tcp.segment`；
  可选加分项：按 (src,sport,dst,dport) 聚合的 `tcp.flow` 汇总事件（SYN→FIN，
  字节数/段数/重传检测（seq 回退）——量力而行，README 说明）。
- **udp**（`udp_decode`，upstream=ipv4，仅消费 protocol=17）：
  sport/dport、length、校验和（0x0000 = 未计算，`errors=["udp_checksum"]` 仅当非零
  且错）、payload。事件 `udp.datagram`。
- 分路语义：链式节点只消费匹配自己的上游事件，其余丢弃（每个锁独立建图互不影响）
  ——在各自 README 与 ADR-027 补记中写明。

encode.py：各目录内 `encode_ipv4(packets, ...)` / `encode_tcp(segments, ...)` /
`encode_udp(datagrams, ...)` 产出字节串；**全链路往返测试**在
`tests/integration/test_tcpip_chain.py`：测试代码组装 ethernet 帧（调用
`protocols.ethernet.encode` 公开 API）承载 IPv4/TCP/UDP → 经**图路径**（链式锁定，非
节点直调）解码 → 断言各层头部字段与最终 payload 字节逐层无损。错误注入：IP 头校验
和错、TCP 校验和错、UDP 长度错、分片包（MF=1）、未知协议号（如 1/ICMP → 被分路丢弃
且计数可见）。属性往返测试 `tests/property/test_tcpip_roundtrip.py` 覆盖三目录
（字节层即可，不必全链）。

参考阅读顺序：ADR-027 与合并后的 `bindings.py`（新机制）→ `protocols/ethernet`
（payload 事件约定）→ `protocols/can`（CRC/错误注入测试风格）。

### 任务 F：SMBus over I2C 分层链（`protocols/smbus`）

**worktree**: `/Users/andylos/mcp_gen/decoded_all_in_one/.worktrees/feat-smbus-decode`
（分支 `feat/smbus-decode`；round-2，由统筹者在 D 并入 main 后创建并通知开工）

**范围**：SMBus 2.0 常用命令子集，作为 ADR-027 机制的**第二条上游链**（i2c → smbus），
验证分层引擎的通用性（与 E 的 eth→ipv4 链互为独立证据）。

- **smbus**（`smbus_decode`，`in: events`，upstream=i2c）：
  消费 `i2c.transfer` 事件（address/read/data_bytes/acks 字段），识别操作类型：
  Byte Write/Read、Byte Data、Word Data（低字节在前）、Process Call（写 2 读 2）、
  Block Write/Read（count 字节 N + N 字节，N≤32；>32 → `errors=["block_len"]`）。
  首字节为 command；`pec: auto/on/off` 参数（auto：尾部 CRC-8 poly 0x07 校验通过
  即视为 PEC 存在；不符 → `errors=["pec"]`）；nack 经 acks 字段透传
  （`errors=["nack"]`）；数据不足 → `truncated`。
- 事件：`smbus.transaction`（op/addr/command/data/pec_ok 字段）；payload.py 注册
  （提取 data 字段字节）。
- encode.py：`encode_smbus(transactions, *, pec=True, ...) -> list[i2c 事务]`——产出
  i2c 事务结构，测试里经 `protocols.i2c.encode` 公开 API 合成波形，再走**图路径**
  （lock i2c → lock smbus）解码往返。属性测试 `tests/property/test_smbus_roundtrip.py`。
- PEC 校验只依赖事件内字节（i2c.transfer 的 addr+data），无法拿到 wire 级细节时如实
  声明假设（README）。

参考阅读顺序：ADR-027 与合并后的 `bindings.py` → `protocols/i2c`（events/payload 与
encode 签名）→ `protocols/can`（测试风格）。

---

## 3. 统筹者的集成流程（子 agent 不执行）

- [ ] round-1 并行派发 B/C/D；收货后逐个核验：验收清单 + 适配度报告 + commit 列表
- [ ] 合并 `core/layered-decode` → main，全量 pytest
- [ ] 合并 `feat/ethernet-decoder` → main，全量 pytest
- [ ] 建 `feat-tcpip-decode`、`feat-smbus-decode` 两个 worktree（分支自新 main），
      派发任务 E、F 并行
- [ ] 合并 `feat/arinc429-decoder` → main（矩阵行/CHANGELOG 冲突裁决）
- [ ] 依次合并 E、F → main，每步全量 pytest + `decodehub validate` 样例
- [ ] 汇总各份适配度报告，输出「解析器成熟度评估」给用户；遗留缺口列入选型表下轮

## 4. 风险与裁决预案

| 风险 | 预案 |
|---|---|
| 并行会话同仓开发（6 个外来 worktree） | 选题已避让；一律不碰其 worktree；合并时 docs 文本冲突逐个裁决 |
| 多 agent 同时想改引擎 | 协议 agent「报告不改引擎」；引擎改动集中在 D（及必要的 D 修复轮） |
| D 的链式机制被 E/F 发现缺陷 | E/F 只报告；统筹者派发聚焦引擎修复，E/F rebase 续作 |
| docs/60-testing.md 与 CHANGELOG 合并冲突 | 文本级冲突，统筹者逐个手工裁决 |
| ARINC 429 gap 定界与速率仲裁歧义 | 参数显式 speed 兜底；auto 仲裁规则与容差写 README |
| Manchester 极性约定流派 | 编码器/解码器自洽 + README 声明所选惯例即可（被动解码本就需标定） |
| 链式锁定的序列化复杂度超预期 | D 可收敛为「链式锁只允许显式声明于 toml/profile，MCP 内自动建链」最小语义，ADR 记录取舍 |
