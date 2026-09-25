# 解析器适配度报告：分层解码链引擎升级（任务 D，2026-09-26）

> 分支 `core/layered-decode`，ADR-027 已定案。本报告是「报文层协议扩展验证解析器
> 设计成熟度」的核心侧证据：引擎此前为什么 hold 不住分层链、本轮改了什么、
> 第二条链（i2c→smbus）的机制可行性论证、以及还剩什么缺口。

## 1. 场景与任务一句话

报文层协议天然分层：上层协议的解码节点要**消费下层协议的事件流**作为主输入
（ipv4 吃 ethernet.frame 的 payload、smbus 吃 i2c.transfer 的字节）——引擎需要
第五种图形状 `chained`（events→events 分层链），并配套锁定编排、新鲜度、序列化、
呈现与增量语义。

## 2. 引擎为什么 hold 不住（缺口现象与根因）

- **现象**：`INPUTS={"in": "events"}` 的节点无法经 `lock_protocol` 建图——
  `build_lock_graph` 的四个分支（anchor 扇入 / analog_direct / digital / sliced）
  全部以「源摄取节点（pick/apick）→ 解码节点」开头，不存在「另一协议锁的图汇
  → 本协议解码节点」的连法；`lock_protocol` 也没有「上游协议必须已锁」的编排。
- **根因**：图模板以**波形**为唯一入口假设。ADR-011 扇入已经证明 events 可以
  扇入节点（sync 端口），但那只是「辅助锚」——主输入仍是本源波形。「事件即
  数据本体」的形状（节点零通道角色、零波形输入）从未被建模，于是绑定字段、
  图模板、会话编排三层都缺位。这是**建模缺口**而非引擎能力缺口：端口类型
  `events` 本就在词表内、DAG 连边与求值天然支持——需要补的只是「绑定声明 →
  图模板 → 锁编排」这条声明链的最后一环。

## 3. 改了什么（机制定案摘要）

定案全文见 [ADR-027](../adr/ADR-027-layered-decode.md)，要点：

1. **绑定**：`ProtocolBinding.upstream: str | None`——纯事件消费者声明；
   与 `requires_sync`（辅助锚，节点另有波形输入）语义刻意区分，注册期拒绝
   互斥组合（upstream × requires_sync/analog_direct/roles）。
2. **建图**：`build_lock_graph` 第五分支——克隆上游锁**整图**（`UP_PREFIX`），
   其汇 `out: events` 直连本协议节点 `in`；端口严格相等校验零放宽（上游汇输出
   非 events → type-match 错误）；`source_inputs` 整体继承上游锁映射（上游是
   扇入锁时天然多源多根，零特判）。
3. **编排**：`_resolve_upstream` 与扇入锚解析同构——上游必须**同源**已锁
   （跨源时间轴不可对齐，ADR-008 v1.2），`{upstream}_source` 参数消歧并物化
   完整键进 params；MCP / CLI / toml / profile 四入口同一条路径。
4. **新鲜度**：锁定时记录上游图结构指纹（`graph_fingerprint`），`run_decode`
   时对比——上游重锁即自动重克隆下游子图（memo 按 type+params 继承，多级链
   同一次 run 自底向上传递重建）；上游已解锁则显式报错。**不静默过期**。
5. **序列化**：档案/内联 toml 原样携带链式锁（上游引用在 params 里）；
   `chain_lock_problems` 声明期校验「上游同源且先声明」（清单顺序即应用顺序），
   `decodehub validate` / `load_profile` / `load_config` 三入口共用；增量运行
   （ADR-025）把上游锁指纹并入下游 sink 指纹，重锁上游即下游重算。
6. **呈现/能力**：`graph_kind="chained"` 渲染路由（解码时序；模拟源切片物化
   委托上游锁的图）；能力目录呈现 `upstream` 依赖与消歧参数；MCP 渐进式暴露
   三阶段工具数不变（链式锁定复用既有工具，零新增）。
7. **通用性证明**：测试内动态注册两个合成协议（不建协议目录），
   `uart → syntha → synthb` 三级链全流程（锁定/解码/新鲜度/序列化/渲染/增量/
   MCP）走通——机制不写死任何协议名。

改动文件：引擎 `decode/bindings.py`、`decode/capabilities.py`；应用层
`app/session.py`、`services.py`、`profile.py`、`config.py`、`runner.py`；呈现
`render/routes.py`；协议目录**零改动**（也无新增目录）。

## 4. 第二条链 i2c → smbus 的机制可行性论证（不实现）

按 ADR-027 机制逐项核对，无需再动引擎：

| 需求 | 机制支撑 | 论证 |
|---|---|---|
| 绑定 | `ProtocolBinding(upstream="i2c", roles=())` | smbus 节点 `INPUTS={"in":"events"}`；i2c 是普通数字路径协议，注册期互斥校验通过（无 requires_sync/analog_direct/roles） |
| 建图 | 克隆 i2c 锁整图，`i2c_decode` 汇 → `smbus_decode.in` | `i2c_decode` 输出 `out: events`（含 `i2c.transfer` 汇总事件，携带 address/read/data_bytes/acks）——端口严格相等天然成立 |
| 事件消费 | smbus 节点按 kind 前缀过滤，只留 `i2c.transfer`（其余 start/addr/data 丢弃） | 任务 F 的分路语义，与合成协议测试同一模式 |
| 参数 | `pec: auto/on/off` 走节点 PARAMS（ADR-021 自动路由）；同源多把 i2c 锁时 `i2c_source` 消歧已内建 | 能力目录自动呈现 |
| 编码/往返 | `encode_smbus` 产出 i2c 事务结构 → `protocols.i2c.encode` 合成波形 → `lock i2c → lock smbus` 图路径解码 | 测试只需公开 API 组装，引擎侧无新依赖 |
| 新鲜度/序列化/增量 | 同链式锁通用语义 | i2c 锁参数（如 stretch_warn_s）变化 → 指纹失配 → smbus 自动重建 |

一个**使用方侧**的注意点（非引擎缺口）：`i2c.transfer` 事件携带的是字节级
`data_bytes` 与 `acks`，线上级细节（时钟拉伸、逐位 ACK 时刻）不在事件里——
SMBus 的 PEC 校验只能基于 addr+data 字节（CRC-8 poly 0x07），任务 F 的 README
需如实声明该假设。这与引擎机制无关，是事件粒度的信息边界。

结论：**机制上完全可行，零引擎改动**；smbus 目录按 ADR-026 自描述即可。

## 5. 还剩什么缺口

1. **「桥接协议」形状未建模**：既消费上游事件**又**读本源波形的节点
   （如假设的「事件锚 + 边带时钟」混合协议）需要第六种形状（upstream × 角色
   并存）；本轮按 YAGNI 在注册期显式拒绝，未来有真实协议再建模。
2. **跨源分层链**：同源约束是有意裁决（时间轴不可对齐），若未来出现「捕获
   侧已知对齐偏移」的场景，需要在 `_resolve_upstream` 外新增显式偏移参数，
   不应悄悄放松。
3. **链式图节点 id 嵌套前缀**：多级链内嵌克隆产生 `up_up_…`（与扇入 `ul_`
   嵌套同性质），inspect_graph 可读性随深度下降；若将来需要，可在
   `inspect_graph` 呈现层做前缀折叠（纯呈现，不动结构）。
4. **上游解码重复求值**：上游锁与下游链内嵌副本各算一次（缓存按锁键隔离）。
   对实时性无碍（数字路径 O(跳变数)），跨锁去重需要全局 memo 失效策略，
   复杂度收益比不划算，暂不做。
5. **真实链协议尚未落地**：ipv4/tcp/udp（任务 E）与 smbus（任务 F）是机制的
   下一批使用方；本轮仅以合成协议证明引擎侧就绪。

## 6. 架构清晰度评价

- **顺**：第五形状完全落在既有扩展点上——绑定声明（ADR-014）、图模板单一
  权威（`build_lock_graph`）、锚解析先例（`_resolve_sync_anchor`）、增量指纹
  （ADR-025）、声明期校验（ADR-015 严格键哲学）各自只需「照姊妹实现再写一份」，
  无一处需要发明新机制；这是前几轮 ADR 持续收敛的直接红利。
- **卡壳点**：`register_binding` 此前只查重复与节点存在，本次新增了形状互斥
  校验——若更早把「绑定形状 = 图形状」的对应关系显式化（而非靠字段组合隐式
  决定），互斥规则可以更早表驱动。目前五形态用 `if upstream / if requires_sync /
  if analog_direct` 分支表达，规模尚可，再增形状时建议改查表。
- **文档自足性**：docs/44 作者视角的「五个决策」表 + ADR-027 使用方语义 +
  docs/71 toml 示例三层齐备；协议作者写 smbus/ipv4 时无需读引擎代码。

## 7. 测试结果摘要

- 基线：`714 passed, 7 skipped`（分支头 1e4081a）；完工：**`741 passed,
  7 skipped`**（新增 27 个引擎单测，既有四种图形状与其全部测试零改动全绿）。
- 新增覆盖：建图形状/克隆保真/多根上游/类型失配拒绝/互斥形状注册期拒绝/
  图指纹；上游未锁/跨源拒绝/消歧物化/未知参数/成环报错/管线 tap 链式锁；
  新鲜度（缺失显错、重锁自动重建、多级传递、未变不重建、overrides 重锁）；
  序列化（profile 往返、链序三态、toml 内联、CLI validate 退出码）；同一源
  多族事件 CSV/JSON/MD 导出 + chained 渲染；增量指纹传播；MCP 路径与三阶段
  工具数不变。
