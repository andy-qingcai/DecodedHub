# 报文层协议扩展 · 多 Agent 统筹实施计划（2026-09-26）

> **执行方式：** 本计划由统筹者（orchestrator）派发多个子 agent 并行执行；每个子 agent
> 在**独立 git worktree** 内工作（用户硬性要求）。步骤用 checkbox（`- [ ]`）跟踪。
> 各 agent 只读「全局约束」+「自己的任务简报」两节即可，其余章节是统筹者的编排信息。

**Goal:** 用 4 个报文层协议场景（USB / Ethernet / MDIO / TCP-IP 分层链）验证 DecodeHub
解码引擎的设计成熟度：能否覆盖绝大多数报文协议形状、架构是否保持清晰；凡引擎 hold
不住之处，**优先优化引擎**，最终要求所有报文都能经引擎解析出来。

**Architecture:** 全部新协议走 ADR-026「一协议一目录」插件路径；TCP/IP 需要的
「协议消费另一协议事件」分层链能力是**已知引擎缺口**（`build_lock_graph` 仅有
digital / sliced / analog_direct / fan-in 四种图形状），由独立的核心升级任务先行补齐
（ADR-027），协议任务再在其上构建。

**Tech Stack:** Python ≥3.11 · numpy/scipy · pytest（属性/往返测试）· matplotlib（render）。

**Spec:** docs/44-decode-authoring-guide.md（逐件契约）· docs/41-decode.md（图引擎与事件
模型）· docs/43-field-spec-guide.md（payload 字段规格）· docs/adr/ADR-026 · ADR-012 ·
ADR-014 · ADR-016 · ADR-004（错误即事件字段）· ADR-005（跳变驱动）。

## Global Constraints（每个子 agent 都必须遵守）

- **工作目录**：只在分配给自己的 worktree 内改动文件；`git add/commit` 也在该 worktree。
  绝对路径见各任务简报。禁止触碰其他 worktree。
- **测试命令**（共享 venv 已验证，conftest 会把本 worktree 的 `src/` 插到 sys.path 最前）：
  ```bash
  cd <你的worktree> && /Users/andylos/mcp_gen/decoded_all_in_one/.venv/bin/python -m pytest
  ```
  **禁止 `pip install` / 改动 `.venv` / 升级依赖**（pyproject 依赖不得增删）。
- **协议 agent 的零侵入约束（ADR-026）**：只允许新增/修改——
  1. `src/decodehub/decode/protocols/<你的协议>/`（本目录即全部）；
  2. `tests/property/test_<proto>_roundtrip.py`（及确需的 `tests/integration/test_<proto>*.py`）；
  3. `docs/60-testing.md` 往返矩阵**末尾**追加一行（减少合并冲突）；
  4. `CHANGELOG.md` 顶部 Unreleased 段加一行；
  5. `docs/assessments/2026-09-26-<proto>-parser-fit.md`（解析器适配度报告，见下）。
  **禁止**改动 `src/decodehub/decode/` 下引擎文件（graph/bindings/contracts/nodes/…）
  与任何**既有**协议目录、render/、app/、mcp_server/。
- **引擎不足时的处理协议**（重要）：在协议目录内用最小 workaround 实现解码；同时在
  适配度报告里写清「现象 → 根因 → 建议的引擎级改动（含 API 草案）」。**不许自行改引擎**
  （多个 agent 并行，引擎冲突由统筹者统一裁决）。
- **命名铁律**：目录名 = 协议名 = `PLUGIN.protocol` = `binding.protocol` =
  `present.protocol` = payload 注册的 `family` = kind 前缀。事件 kind 一律
  `<proto>.<名>`；解码错误是事件 `errors` 字段而非异常（ADR-004）；解码算法跳变驱动、
  不重采样（ADR-005）；节点纯函数（ADR-002）；`PARAMS` 每项必附 `doc`。
- **必备件**：`__init__.py`（PLUGIN + 导入顺序 decode→binding→present→payload→encode）、
  decode.py、events.py、encode.py、binding.py、present.py、README.md（六小节）、
  payload.py（按需）。`tests/unit/test_plugin_contracts.py` 必须过。
- **诚实不支持**：超出范围的能力（如 USB HS、Ethernet 100BASE-TX、IPv6）显式发
  unsupported/告警事件或在 README 声明，不得臆测解析（i3c 先例）。
- **提交规范**：小步提交，`feat(decode): …` / `test(decode): …` / `docs(decode): …`。
- **完工自检**（对照 docs/44 §5 验收清单）：`pytest` 全绿；`python -c "import decodehub.decode"`
  无启动期错误；`capabilities.protocol_catalog()` 出现新协议；事件 `to_dict()` 过 schema。
- **最终汇报**：返回——做了什么、测试结果（真实数字）、命中了哪些引擎缺口、提交了哪些
  commit（hash + message）。

---

## 1. 背景与选型

### 1.1 现状（main @ f6d7f31）

已有 13 个协议插件：uart / i2c / spi / i3c / avsbus / uplink / downlink / swd / jtag /
can(含 FD) / i2s / sdio / emmc。基线测试 **556 passed, 7 skipped**。
解码引擎四类图形状：digital / sliced / analog_direct / fan-in（锚定扇入）。
事件粒度双轨先例：i2c（细粒度 + transfer 汇总）；payload 提取先例：can/uart/spi 等。

### 1.2 报文层候选全景

| 候选 | 报文层形态 | 引擎压力轴 | 本轮 |
|---|---|---|---|
| **USB 2.0 LS/FS** | NRZI+位填充的分组总线 | 多通道差分、位级同步/去填充、PID 分类、CRC5/16、事务级聚合 | ✅ A |
| **Ethernet 10BASE-T** | Manchester 双相编码 MAC 帧 | 无时钟双相线码（新轴）、帧定界、FCS-32、字节 payload 提取 | ✅ B |
| **MDIO Clause 22/45** | 时钟同步管理帧 | 2 线同步采样、turnaround 三态、clause 自动识别 | ✅ C |
| **TCP/IP 分层链** | Ethernet→IPv4→TCP/UDP | **跨协议事件链（引擎新形状）**、逐层校验和、端口分路 | ✅ E（依赖 D+B） |
| 引擎升级：分层链 | — | events→events 节点、链式锁定编排 | ✅ D（先行） |
| LIN 2.x | UART 帧+增强校验 | break 检测、classic/enhanced checksum | 下轮 |
| SMBus/PMBus | I2C 之上应用层 | 第二条分层链消费路线（验证 D 的通用性） | 下轮 |
| 1-Wire | 单线时隙 | 时间片型无时钟协议 | 下轮 |
| Modbus RTU / ARINC 429 / MIL-1553 / SPDIF | 各形态 | 广度 | 下轮 |

选型理由：A/B/C 覆盖三种互不相同的物理层形状且都无需引擎改动（验证「一协议一目录」
零侵入承诺的真实边界）；E 是分层解析的试金石，**预期能击穿引擎**，正好落实「hold 不住
就优先优化解析器」的要求；D 是它的前置引擎升级。

### 1.3 Worktree / 分支布局（全部基于 main）

| worktree（`.worktrees/` 下） | 分支 | 基于 | 任务 |
|---|---|---|---|
| `core-layered-decode` | `core/layered-decode` | main | D 引擎分层链 |
| `feat-usb-decoder` | `feat/usb-decoder` | main | A USB |
| `feat-ethernet-decoder` | `feat/ethernet-decoder` | main | B Ethernet |
| `feat-mdio-decoder` | `feat/mdio-decoder` | main | C MDIO |
| `feat-tcpip-decode` | `feat/tcpip-decode` | main（并入 D+B 后重建） | E TCP/IP |

**合并顺序（统筹者执行）**：D → B → A → C → E；`docs/60-testing.md` 矩阵行与
`CHANGELOG.md` 的文本冲突由统筹者逐个裁决。每步合并后在 main 跑全量 pytest。

### 1.4 适配度报告（每个 agent 必交）

`docs/assessments/2026-09-26-<任务名>-parser-fit.md`，用中文，结构：
1. 场景与协议形状一句话；2. 用到的引擎能力清单（逐项：绑定/图形状/事件/payload/呈现）；
3. **引擎缺口**（现象、根因分析、临时 workaround、建议引擎改动与 API 草案；无则写「无」）；
4. 架构清晰度评价（目录契约是否够用、文档是否自足、哪里卡壳）；5. 测试结果摘要。

---

## 2. 任务简报

### 任务 A：USB 2.0 Low/Full-Speed 被动解码器（`protocols/usb`）

**worktree**: `.worktrees/feat-usb-decoder`（分支 `feat/usb-decoder`）

**范围**：从 D+/D− 数字差分对被动解码 USB 2.0 低速/全速包。不做高速（480M，
480MHz 级边沿超出跳变 IR 语义，README 声明 unsupported）。

物理层与符号：
- 差分状态 J/K：FS 时 J = D+高/D−低，LS 极性相反；SE0 = 双低，SE1 非法（错误事件）。
- NRZI 解码 + **位去填充**（6 个连续 1 后自动删 0；`bit_stuff` 错误注入可检）。
- SYNC：FS `00000001`（KJKJKJKK），LS 同 pattern；EOP：SE0 ≥ 2 bit 后回 J。
- 复位：SE0 持续 > 2.5 µs（LS > 50 µs 用参数下限区分）→ `usb.reset` 事件。

包层（PID 低 4 位 = 高 4 位取反，不符 → `errors=["pid"]`）：
- Token：IN/OUT/SETUP（ADDR7+ENDP4+CRC5）、SOF（帧号 11bit+CRC5）→ `usb.token` / `usb.sof`。
- Data：DATA0/DATA1（CRC16，payload 0..1023）→ `usb.data`；DATA2/MDATA → `usb.unsupported`。
- Handshake：ACK/NAK/STALL/NYET → `usb.handshake`；PRE/PING/SPLIT → `usb.unsupported`。
- **事务级汇总**（i2c.transfer 先例）：`usb.transaction` = token +（可选 data）+ handshake
  聚合事件，含 addr/endp/方向/握手结果/data 长度/CRC 结果。

事件字段参考 `CanEvent` 风格（单类多 kind 亦可）。错误码：`pid / crc5 / crc16 /
bitstuff / se1 / truncated / se0_glitch`，README 成表。

参数（`PARAMS`，全部带 doc）：`dp`、`dm`（角色名建议 `dp`/`dm`，可缺省 dm→由 dp 单线推）、
`speed: auto/fs/ls`（auto 依 SYNC 后 EOP 的 J 极性仲裁）、`bit_stuff: bool=True`。

encode.py：`encode_usb(transactions, *, speed="fs", jitter_ui=0, drift_ppm=0,
bitstuff_error_at=None, crc_error_at=None, idle_bits=2.0) -> DigitalWave(dp,dm)`。
transactions 为结构化事务列表（token 类型/addr/endp/data bytes/handshake）。

测试：往返矩阵（FS/LS × token/data/handshake × payload 0/8/64/1023 随机字节，边界
0x00/0x55/0xAA/0xFF）；位填充边界（恰好 6 个 1）；CRC5/16 错误注入检出且不中断；
truncated 恢复；跨包连续事务流。参考阅读顺序：`protocols/uart`（锚定采样）→
`protocols/can`（位级+CRC+单类多 kind）→ `protocols/i2c`（双粒度事件）。

### 任务 B：Ethernet 10BASE-T 解码器（`protocols/ethernet`）

**worktree**: `.worktrees/feat-ethernet-decoder`（分支 `feat/ethernet-decoder`）

**范围**：从 TD+/TD− 数字差分对被动解码 10BASE-T Manchester 编码的 MAC 帧。
100BASE-TX（4B/5B+MLT-3）README 声明 unsupported。

物理层：
- Manchester 双相解码（**新线码轴**）：每位中间必有跳变；跳变方向定义位值——采用
  IEEE 802.3 惯例并**在 README 写明所选约定**（编码器/解码器自洽即可，往返测试兜底）。
- 前导码 7×0x55 + SFD 0xD5 定界；帧间最小间隔 96 bit（IFG，可作帧边界恢复点）。

MAC 帧解析（`ethernet.frame` 事件，双粒度可只此一级）：
- dst(6)/src(6)/Type-or-Length(2)：≥0x0600 → EtherType（0x0800 IPv4、0x0806 ARP、
  0x8100 VLAN 单 tag 透传并标记字段）；≤1500 → 长度 + LLC（标记 `llc: bool`）。
- payload 46..1500（不足 46 的填充诚实记录 `padded: bool`）；FCS-4 = CRC-32 校验
  （`errors=["fcs"]`）。
- 异常帧：runt（<64B）、giant/oversize、对齐错（非整字节）→ errors 字段，解码不中断。

**payload 提取是硬要求**：frame 事件携带 payload 字节；`payload.py` 注册提取器
（ADR-016）——这是后续 TCP/IP 分层链的挂载点。

参数：`tdp`、`tdm` 角色；`speed=10m`（enum，仅 10m，doc 说明其余 unsupported）。

encode.py：`encode_ethernet(frames, *, ifg_bits=96, preamble_bits=56, jitter_ui=0,
fcs_error_at=None, runt_at=None) -> DigitalWave(tdp,tdm)`；frames 元素
(dst_mac, src_mac, ethertype_or_len, payload_bytes)，MAC 用 int 或 6 字节。

测试：往返矩阵（随机 payload 46..1500 × 多帧连续 × MAC 广播/组播）；FCS 错误检出；
runt/giant/对齐错误；IFG 扰动；preamble 缺损同步恢复。参考：`protocols/can`
（CRC 与帧恢复）+ `protocols/i2s`（双通道差分取样惯例）。

### 任务 C：MDIO Clause 22/45 解码器（`protocols/mdio`）

**worktree**: `.worktrees/feat-mdio-decoder`（分支 `feat/mdio-decoder`）

**范围**：MDC/MDIO 两线管理接口（IEEE 802.3 Clause 22 & 45），以太网 PHY 寄存器
读写的报文层。时钟同步采样（spi/avsbus 先例），2 线数字路径。

帧结构：
- Clause 22：Preamble(≥32×1) + ST=`01` + OP(read=`10`/write=`01`) + PHYAD(5) +
  REGAD(5) + TA（read 为 Z0——数字捕获中建模为 2 bit，第 2 bit=0 校验）+ Data(16)。
- Clause 45：ST=`00` + OP(addr=`00`/write=`01`/read=`10`/post-inc-read=`11`) +
  PRTAD(5)+DEVTYPE(5)（地址操作）或 PRTAD(5)+TA+Data(16)（数据操作）。
- `clause: auto/c22/c45` 参数：auto 按 ST 位判定；preamble 计数不足 → `errors=["preamble"]`
  （可配 `min_preamble`，默认 32）；TA 非法 → `errors=["ta"]`；截断 → `truncated`。

事件：`mdio.frame`（clause/op/phy/dev/reg/data/value 字段），或单类多 kind（自选，
README 说明）。无 payload 提取需求则不建 payload.py（i3c/avsbus 先例）。

encode.py：`encode_mdio(ops, *, clause=22, preamble_len=32, jitter_ui=0,
ta_error_at=None) -> DigitalWave(mdc,mdio)`。

测试：往返矩阵（c22 read/write × c45 addr/write/read/post-inc × 随机地址与数据）；
preamble 边界（恰好 32 / 31）；TA 错误检出；连续背靠背操作；MDC 占空比扰动。
参考：`protocols/spi`（时钟同步 + require_any 角色）、`protocols/avsbus`。

### 任务 D：引擎升级——分层解码链（`core/layered-decode`）

**worktree**: `.worktrees/core-layered-decode`（分支 `core/layered-decode`）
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

**worktree**: `.worktrees/feat-tcpip-decode`（分支 `feat/tcpip-decode`）
**前置**：仅可在「core/layered-decode 与 feat/ethernet-decoder 已并入 main 之后」开工
（统筹者会先建好该 worktree 并说明基线）。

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

参考阅读顺序：`core/layered-decode` 合并后的 ADR-027 与 `bindings.py`（新机制）→
`protocols/ethernet`（payload 事件约定）→ `protocols/can`（CRC/错误注入测试风格）。

---

## 3. 统筹者的集成流程（子 agent 不执行）

- [ ] round-1 并行派发 A/B/C/D；收货后逐个核验：验收清单 + 适配度报告 + commit 列表
- [ ] 合并 `core/layered-decode` → main，全量 pytest
- [ ] 合并 `feat/ethernet-decoder` → main，全量 pytest
- [ ] 建 `feat-tcpip-decode` worktree（分支自新 main），派发任务 E
- [ ] 合并 `feat/usb-decoder`、`feat/mdio-decoder` → main（矩阵行/CHANGELOG 冲突裁决）
- [ ] 合并 `feat/tcpip-decode` → main，全量 pytest + `decodehub validate` 样例
- [ ] 汇总各份适配度报告，输出「解析器成熟度评估」给用户；遗留缺口列入选型表下轮

## 4. 风险与裁决预案

| 风险 | 预案 |
|---|---|
| 多 agent 同时想改引擎 | 已用「报告不改引擎」约束隔离；缺口统一由 D 或收尾轮实现 |
| docs/60-testing.md 与 CHANGELOG 合并冲突 | 文本级冲突，统筹者逐个手工裁决 |
| USB LS/FS auto 仲裁歧义 | 参数允许显式 speed=fs/ls 兜底，auto 仲裁规则写 README |
| Manchester 极性约定流派 | 编码器/解码器自洽 + README 声明所选惯例即可（被动解码本就需标定） |
| 链式锁定的序列化复杂度超预期 | D 可收敛为「链式锁只允许显式声明于 toml/profile，MCP 内自动建链」最小语义，ADR 记录取舍 |
