# SMBus 解析器适配度报告（任务 F：`i2c → smbus` 分层链）

- 日期：2026-09-26
- 分支 / worktree：`feat/smbus-decode` @ `.worktrees/feat-smbus-decode`
- 基线：`integration/packet-layer` @ cd909cd（含 ADR-027 引擎第五图形状）
- 作者视角参照：docs/44（六件套契约）+ ADR-027（链式使用方语义），
  **全程未读引擎源码即完成绑定/建图/锁定/序列化接入**（仅解码器实现期
  对照了 `protocols/i2c` 的事件字段与 encode 签名）。

## 1. 场景与协议形状（一句话）

SMBus 2.0 常用命令子集（Send/Receive Byte、Write/Read Byte、Word 低字节在前、
Process Call、Block Write/Read N≤32、PEC=CRC-8 poly 0x07）复用 I2C 物理层，
本插件**不接触波形**，以 ADR-027 分层链消费上游 `i2c.transfer` 汇总事件的
字节级摘要，重构事务语义——引擎分层机制的**第二条互不相同上游**的真实使用方。

## 2. 用到的引擎能力清单

| 能力 | 用法 | 使用方评价 |
|---|---|---|
| 绑定（ADR-014/027） | `ProtocolBinding(protocol="smbus", node_type="smbus_decode", roles=(), upstream="i2c")` | 一个字段挂链；注册期互斥校验（roles/needs 必须为空、与 requires_sync/analog_direct 互斥）在启动期把形状写错挡住 |
| 图形状（chained） | `INPUTS={"in": "events"}`；建图全由引擎完成：克隆上游 i2c 锁整图（`up_` 前缀）、`up_i2c_decode:out ──▶ smbus_decode:in` | inspect_graph 可读（3 节点）；端口类型严格相等天然成立，协议侧零感知 |
| 锁定编排 | `lock i2c → lock smbus`；上游未锁 → `ProtocolLockError("上游尚未…")`；同源多把 i2c 锁时 `i2c_source` 消歧参数由引擎自动注入白名单与能力目录 | 编排零协议侧代码；`{upstream}_source` 物化进 params 使档案/重建/指纹三处共用，档案 save/open 往返实测通过 |
| 新鲜度 | `upstream_fp` 指纹 + run_decode 自动重克隆 | 本任务未单测重锁场景（引擎合成协议测试已覆盖同语义）；真实链的档案重建路径已测 |
| 分路语义 | 节点按 kind 前缀过滤，只消费 `i2c.transfer`，丢弃 start/addr/data 细粒度事件 | 简单直接；两层报告（`cap1\|i2c` + `cap1\|smbus`）并存实测成立 |
| 事件（ADR-004/016 基座） | `smbus.transaction`（op/addr/command/data/pec_ok），错误为 `errors` 字段：`pec`/`block_len`/`unsupported` 新增 + `nack`/`truncated`/`no-address` 上游透传；`register_error_codes`（mdio/can 先例）在 decode.py 注册 | schema 注册经 present.kind_cn/event_fields 自动完成；to_dict 全测试过校验 |
| payload（ADR-016） | `register_payload_extractor("smbus", …)` 提取 `data` 字段字节 | 与 i2c 提取器同构，一行注册 |
| 呈现（ADR-013） | `SMBus·事务` 中文名、label 内容列（附 ASCII 摘要）、CSV 专有列 `smbus_op/smbus_addr/smbus_cmd/smbus_pec/smbus_data_hex`（全前缀化，并集独特）、preview_kinds | 列名前缀化是 mdio/lin 先例的自然延续——绕开了「先到先得去重」的撞名坑 |
| 编码对齐 | `encode_smbus` 产出 **i2c 事务结构列表**，喂公开 API `protocols.i2c.encode.encode_i2c` 合成波形——链式协议的编码端自然分解为「本层语义 → 上层结构」，与图的分层完全同构 | 这个组合点无需任何引擎支持，往返测试即 `encode_smbus → encode_i2c → i2c 解码 → smbus 解码` 四段直连 |

### 2.1 专项评估：字节级摘要上游（i2c.transfer）链式消费够不够用

**够用，但有明确的信息边界，且边界可被一层 PEC 校验大部分弥补。**

`i2c.transfer` 提供 `address / is_10bit / read / data_bytes / acks / errors /`
时间戳。够用的部分：操作归类（总长 + 字节语法）、PEC 校验（地址字节可由
`addr`+`read` 重构，覆盖规则只需字节）、nack/truncated 透传、时间戳/呈现。

不够用的部分（**根因在上游事件粒度，非链式机制**）：i2c 解码端把「写 phase +
重复 START 读 phase」合并为同一 transfer 且**两 phase 的字节边界不在事件里**，
于是读方向出现字节语法歧义——

| 歧义 | 线上形状 | 可否判别 |
|---|---|---|
| block read(count=3) vs process_call | 同为 5 字节 `[cmd,a,b,c,d]` | **可**：两者 PEC 覆盖的字节布局不同（读地址字节插入位置不同），逐候选校验 CRC 即判别；无 PEC 时按固定形状优先（文档化约定） |
| block read/write(count=1) vs word | 同为 3 字节 `[cmd,1,x]` vs `[cmd,lo=1,x]` | **不可（原理性）**：字节全同、PEC 覆盖布局也全同——被动解码无解，恒按 word 归类；合成端对 count=1 直接 ValueError |

workaround（协议目录内，零引擎改动）：归类改为**候选列表**（固定形状优先 +
block 低优先候选），`pec=on/auto` 下用 PEC 覆盖校验充当**形状判别器**；
`pec=off` 按约定归类。所有假设在 `protocols/smbus/README.md` 假设 A1–A7 成文。

**结论**：链式消费「够用」——第二条真实链证明任意字节级事件上游都能零引擎
改动挂链；代价是下游继承上游的信息边界。若要彻底关闭歧义类，见 §3.2 的
一条加法建议。

## 3. 引擎缺口

### 3.1 能力目录为链式协议展示不可配的 slicer 参数（已实测复现，轻微）

- **现象**：`capabilities.protocol_catalog()["smbus"]["params"]` 含
  `threshold / hysteresis / names`（标注「模拟源切片时」）；但对数字源
  `lock_protocol(st, "smbus", {"threshold": 1.2})` 被「未知参数」拒绝
  （实测输出：`smbus 可配参数: ['i2c_source', 'pec']`）。链式锁图**永不含
  slicer 节点**（build_lock_graph 的 upstream 分支早于切片分支），目录在
  展示永远不会被接受的参数。
- **根因**：`capabilities.py` 按 `not binding.analog_direct` 一刀切附加
  slicer 参数文档，未排除 `binding.upstream`；lock 侧白名单（services.py）
  只在 `cap.digital is None` 时放行 slicer 参数，两侧不对称。
- **影响**：轻微——LLM/用户被误导以为可配，实际配置会被严格拒绝（不静默）。
- **workaround**：协议侧无需处理（README 只文档化 `pec` 与 `i2c_source`）。
- **建议引擎改动**（一行）：`capabilities.py` 附加 slicer 参数的条件改为
  `if not binding.analog_direct and not binding.upstream`。与 ADR-027
  「链式协议是纯事件消费者，不接触原始波形」的语义一致。

### 3.2 上游事件信息边界：建议 i2c.transfer 增补 phase 边界字段（加法、向后兼容）

- **现象**：见 §2.1——组合事务合并后，下游无法从事件还原「读 phase 从第几个
  字节开始」，产生 count=1/3 归类歧义（count=3 已被 PEC 判别弥补，count=1
  原理性无解）。
- **根因**：`i2c.transfer` 是为「波形 → 字节摘要」设计的发布语言；ADR-027
  让它同时成为下游协议的**主输入**，信息需求升级了而字段未升级。这是事件
  粒度问题，不是链式机制缺陷（换任何事件级上游都会遇到同类的「摘要丢细节」）。
- **workaround**：本插件用 PEC 判别 + 文档化约定（§2.1）。
- **建议引擎改动**（协议 agent 只提议，不动引擎）：`I2cEvent` 增加可选字段
  `sr_byte_index: int | None = None`（`i2c.transfer` 专属：最后一次重复 START
  前累计的数据字节序号；无 Sr 恒 None）。i2c 解码端已有该信息（repeat-start
  处 `len(tr["bytes"])`），一行即可填充；present.event_fields 增补声明；
  schema 版本不变（加法字段、缺省 None 向后兼容）。下游 smbus 即可按
  `data_bytes[:sr_byte_index] / [sr_byte_index:]` 精确切分 write/read phase，
  歧义类整体消失，block read count=1 也可判别。

### 3.3 其余机制：无缺口

绑定/建图/锁定编排/同源约束/消歧参数/新鲜度指纹/档案与 toml 链序校验/增量
指纹传递/MCP 渐进式暴露，在本链上全部按 ADR-027 语义一次通过，零 workaround。

## 4. 架构清晰度评价

- **机制的通用性得到正面检验**：i2c→smbus 与 ethernet→ipv4 是两条上游形状
  不同的链（i2c 上游是「双通道数字波形协议 + 细粒度/汇总双轨事件」，ethernet
  是「差分对包协议 + 单帧事件」），二者在引擎侧共用同一份 chained 语义、
  零特判零白名单——「机制非为单一协议特设」成立。
- **协议作者体验顺**：docs/44 的「五个决策」表直接给出 upstream 行的完整
  决策路径；binding 一字段 + 节点 `in: events` 即完成挂链；编码端自然分解为
  「本层语义 → 上层事务结构」的组合，与图分层同构，无需任何约定外的设计。
- **两个小摩擦**：(a) 三个清单快照单测（plugin_contracts / presentation /
  runtime_capabilities）硬编码协议清单，新增协议是机械必改点（ethernet/a429
  先例相同，已在提交信息注明）；(b) §3.1 的目录参数噪音——建议随引擎修复轮
  收掉。
- **命名与文档自足性**：目录名=协议名=kind 前缀=binding.protocol 的铁律 +
  README 假设 A1–A7 成文，歧义与不支持范围（Quick、10-bit、Block Process
  Call、Host Notify）全部显式声明，符合「诚实不支持」哲学。

## 5. 测试结果

- 全量：**757 passed, 7 skipped**（基线 741 passed, 7 skipped + 本任务新增 16）。
- 新增测试：
  - `tests/property/test_smbus_roundtrip.py`（SMB1，8 用例）：全操作词表 ×
    pec on/off × 随机 addr/command/data（掺边界字节）× freq {50k,100k,400k}
    往返零误差；count=3 歧义判别锚点；auto 探测/翻转报错；编码端 fail fast；
    final_nack 透传。
  - `tests/integration/test_smbus_chain.py`（SMB2/SMB3，8 用例）：图路径
    （lock i2c → lock smbus）逐字段无损 + 锁元数据（graph_kind/upstream_key/
    指纹/注入映射）+ 两层报告并存 + 档案往返；错误注入：PEC 翻转（auto 报
    `pec` 不中断）、write/read 侧 block 33、波形截断、读 NACK 透传。
- 完工自检（docs/44 §5）：`import decodehub.decode` 无启动期错误；
  `protocol_catalog()` 出现 smbus 且 `upstream="i2c"`；事件 to_dict 过 schema；
  CSV 列名并集独特（快照单测守护）。
