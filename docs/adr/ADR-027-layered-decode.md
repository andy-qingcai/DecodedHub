# ADR-027 · 分层解码链：协议解码节点以另一协议的事件流为主输入（binding.upstream）

- 状态：已接受（2026-09-26）
- 背景：报文层协议验证轮（docs/plans/2026-09-26-packet-layer-expansion.md）需要
  `ethernet → ipv4 → {tcp,udp}` 与 `i2c → smbus` 两条**分层链**：上层协议的解码
  节点以**下层协议的事件流为主输入**（如 ipv4 消费 ethernet.frame 的 payload）。
  核查确认引擎缺口：`build_lock_graph` 仅有 digital / sliced / analog_direct /
  fan_in 四种图形状，`INPUTS={"in":"events"}` 的节点无法经 `lock_protocol` 建图，
  也无法把上游事件注入它的输入端口。

## 决策

### 1. 绑定字段 `upstream`——与 `requires_sync` 扇入语义刻意区分

`ProtocolBinding` 新增 `upstream: str | None`：声明"本协议消费 upstream 协议的
事件流"。两者是不同的图形状，不可互换：

| | `requires_sync`（ADR-011 扇入） | `upstream`（ADR-027 分层链） |
|---|---|---|
| 上游事件的地位 | **辅助锚**（sync 端口：帧网格/槽位基准） | **主输入**（in 端口：被解析的数据本体） |
| 本协议的波形输入 | 有（本源 analog/digital 照常接入） | **无**（纯事件消费者，`roles/needs` 必须为空） |
| 图形状 | `fan_in`（analog + events 扇入） | `chained`（events → events 直连） |

`register_binding` 在注册期拒绝互斥组合：`upstream` 与 `requires_sync`、
`analog_direct`/`precond_node_type`、或任何通道角色/需求共存即 `ValueError`——
链式协议是纯事件消费者，这些字段对它没有意义，静默忽略违背"未知即报错"哲学。
机制不写死任何协议名：`upstream` 是协议名字符串，任何 events→events 节点对都
可链（含同协议多实例自链，如两把 i2c 锁 i2c1→i2c2 两遍解码）——本轮用测试内
注册的两个合成协议（不建协议目录）证明通用性。

### 2. 建图：`build_lock_graph` 第五形态（chained）

锁定链式协议时克隆**上游锁的整图**（`UP_PREFIX = "up_"` 前缀，锚扇入克隆
`UL_PREFIX` 的姊妹实现），上游图**汇**（无出边节点，即其解码节点）的 `out:
events` 直连本协议解码节点的 `in`：

```
源 → [pick/slice/…/解码节点]  ←── 上游锁整图（锁定时克隆）
              │ events
              ▼
        <proto>_decode(in: events)   ←── 本协议（无自有 pick/slice 节点）
```

- **端口类型严格相等不变**：连边合法性仍全部由 `graph.validate` 五规则把关，
  上游汇输出非 `events`（如手误 tap 到 slicer）得到 type-match 校验错误，
  校验器零放宽。
- **注入点继承**：链式锁的 `source_inputs`（图内需注入 Capture 的节点 → 源别名）
  整体沿用上游锁的映射加前缀——上游若是扇入锁（多源多根），同一份结构规则
  天然覆盖，应用层零特判。
- **图形状元数据**：`binding.graph_kind_for` 返回 `"chained"`，呈现/回写按此
  分派（渲染路由表 ROUTES 登记"解码时序"一行），禁止嗅探节点 id 的既有裁决不变。
- 分路语义：链式节点**只消费匹配自己的上游事件**（按 kind 前缀过滤，其余丢弃）
  ——每个锁独立建图互不影响；上游协议自己的报告照常存在，两层事件并存于同一源。

### 3. 锁定编排：上游必须同源先锁

`lock_protocol` 对 `upstream` 绑定新增会话编排 `_resolve_upstream`（与扇入的
`_resolve_sync_anchor` 同构）：

- **同源硬约束**：候选锁 = `l.protocol == upstream 且 l.source == 本源别名`。
  分层链消费的是上游**报告内的事件**，跨源时间轴不可对齐（ADR-008 v1.2 裁定），
  不做隐式跨源链。
- **消歧**：同源多把上游锁（ADR-023 实例名）时用 `{upstream}_source` 参数指定
  （完整键 `源|实例名` / 实例名；仿 `uplink_source` 惯例，自动进入参数白名单与
  能力目录文档）；唯一上游锁时缺省。
- **物化**：命中后把完整上游锁键写回 `params[{upstream}_source]`——档案序列化、
  参数重建、增量指纹三处共用同一引用，不需第二次消歧。
- 上游未锁定 → 清晰的 `ProtocolLockError`（提示先在同源 `lock_protocol` 上游）。
  四条入口（MCP `lock_protocol` / CLI+`decodehub.toml` / 工程档案 / 管线 tap 链式
  锁）全部经同一编排，无旁路。

### 4. 新鲜度：指纹对比 + 自动重克隆（拒绝静默过期）

链式锁在锁定时内嵌上游子图快照（与扇入同构），上游重锁（解锁→重锁、或
run_decode overrides 重建）后快照即过期。三案择一：

- **采纳：指纹对比 + 解码时自动重克隆。** 锁定时记录上游图结构指纹
  （`bindings.graph_fingerprint`：节点 (id,type,params) + 边的规范化 JSON 哈希，
  ADR-025 内容寻址哲学的图级翻版）；`run_decode` 对每把链式锁先比对当前上游锁
  指纹——一致直接用（零开销）；不一致经 `build_lock_graph` 唯一权威重建本锁图
  （memo 按 type+params 继承，未变节点零重算），多级链在**同一次 run 内自底向上
  依次重建**（下游指纹对比的是已刷新的上游图）。上游锁已不存在 → 显式
  `ProtocolLockError`，绝不拿过期子图静默解码。
- 否决：**显式失效（报错要求重锁下游）**——多级链（eth→ipv4→tcp/udp）每改一次
  上游参数就要手工重锁每一层，CI/`decodehub.toml` 批量路径无交互用户可修正，
  把可自动修复的状态升级成人肉流程。
- 否决：**锁定时直接引用上游实时图（不克隆）**——链式锁图必须在锁定时自洽
  （inspect_graph/序列化/求值缓存都以锁为边界），"图内引用外部活对象"破坏
  ProtocolLock 的值语义，且与扇入的既有心智模型冲突。

### 5. 序列化与声明期校验

- **档案（ADR-009）**：链式锁是普通协议锁，`(source, protocol, params, name)`
  原样入 JSON；上游引用在 `params[{upstream}_source]` 里随 params 固化。
  `open_project` 按清单顺序逐把 `lock_protocol`——上游先声明即天然重建链。
- **`decodehub.toml`（ADR-015）**：内联 `decode.locks` 数组形式表达链，解析期
  即校验链序（与档案共用 `profile.chain_lock_problems`）；`decodehub validate`
  对档案引用的锁复检同一规则。
- **链序规则**：链式锁的上游锁必须 (a) 能在同一清单定位（`{upstream}_source`
  参数或同源唯一上游锁），(b) 位置在本锁**之前**（清单顺序即应用顺序）。
  违反在声明期报出，不等应用期才炸"上游未锁定"。
- **增量运行（ADR-025）**：上游锁的指纹并入链式下游的 sink 指纹（管线 `tap_fp`
  的姊妹机制）——重锁上游即下游重算，即使下游自身参数与源文件未变。

### 6. MCP 渐进式暴露

链式锁定不新增任何工具（复用 `lock_protocol`/`run_decode`/…），三阶段工具数
（6/11/19）不变。能力目录 `capabilities.protocol_catalog()` 每项新增 `upstream`
字段呈现依赖关系，并把 `{upstream}_source` 消歧参数并入参数文档——LLM 在
`list_capabilities` 即可看到"锁 ipv4 前须先在同源锁 ethernet"。

## 备选方案

| 方案 | 否决理由 |
|---|---|
| 复用 `requires_sync` 表达分层链 | 语义错位：扇入的上游事件是**辅助锚**，节点另有本源波形主输入；分层链的事件是**数据本体**且节点无通道。强行复用会逼出"锚协议=主输入+roles 为空"的特判分支，两种形状的校验/编排/文档互相污染 |
| 放宽图校验允许隐式类型转换 | 违反端口严格相等铁律（ADR-002）；events 本就是词表内类型，无需放宽 |
| 上游事件经管线 tap 语义"外挂"给下游 | 管线是独立报告 sink（ADR-019），不产出协议锁、无参数路由/档案往返/能力目录，承载不了"一个协议"的完整生命周期 |
| 引擎内建"已知链"清单（ethernet→ipv4…） | 写死协议名违背 ADR-026 目录自描述方向；机制必须对任意 events→events 协议成立（本轮以合成协议测试证明） |
| 下游图持有上游锁的活引用（不克隆） | 破坏锁图自洽与值语义；上游解锁/重建时图悬空，见决策 4 |

## 后果

- 正面：报文层分层链成为**绑定声明**（一个字段）而非引擎特判；两条互不相同
  上游的链（ethernet→ipv4→tcp/udp、i2c→smbus）可在零引擎改动下由协议目录实现；
  新鲜度由指纹机制兜底，批处理路径无静默过期；通用性由合成协议测试锚定。
- 负面：链式锁图内嵌上游子图，多级链节点 id 出现 `up_up_…` 嵌套前缀
  （inspect_graph 可读但冗长，与扇入 `ul_` 嵌套同性质）；同一上游解码在
  上游锁与下游链内各求值一次（缓存按锁键隔离，不共享——扇入先例同样如此）；
  声明期多一类链序校验错误面。
