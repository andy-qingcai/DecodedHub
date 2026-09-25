# 解析器适配度报告：TCP/IP 分层链（任务 E，2026-09-26）

> 协议目录 `src/decodehub/decode/protocols/{ipv4,tcp,udp}/`，分支
> `feat/tcpip-decode`（基线 integration/packet-layer @ cd909cd）。
> 本报告是「报文层协议扩展验证解析器设计成熟度」的**分层链真实使用方**证据：
> ADR-027 引擎机制 + 第一个非合成的多级链（`ethernet → ipv4 → {tcp, udp}`）。

## 1. 场景与协议形状

以太网帧承载的 IPv4 包、再承载的 TCP 段与 UDP 数据报——**纯事件消费者**
的两级三层链：ipv4 消费 `ethernet.frame`（EtherType 0x0800）的 payload 字节，
tcp/udp 再按 IP 协议号（6/17）分路消费 `ipv4.packet` 的 payload 字节；每层
自带校验和（IP 头校验和 / TCP 伪头 / UDP 可选伪头）、TCP 另有流级汇总事件。
形状要点：无自有波形输入、事件即数据本体、跨层耦合只经事件字段、按字段
（kind/ethertype/protocol）分路。

## 2. 用到的引擎能力清单

| 能力 | 用法 | 结果 |
|---|---|---|
| `binding.upstream`（ADR-027 核心） | ipv4 `upstream="ethernet"`、tcp/udp `upstream="ipv4"`，`roles/needs` 全空（纯事件消费者，注册期互斥校验通过）；`{upstream}_source` 消歧参数 + `tool_params_doc` 一并声明 | 一次通过；`protocol_catalog()` 正确呈现 `upstream` 依赖与消歧参数 |
| `chained` 图形状 | 多级链嵌套克隆：tcp 锁图 = `up_up_pick → up_up_ethernet_decode → up_ipv4_decode → tcp_decode`；`graph_kind_for` 返回 `chained`，渲染/导出走既有路由 | 建图/校验零放宽一次通过；`inspect_graph` 可读（前缀冗长但结构清晰，ADR-027 已声明） |
| 锁定编排（`_resolve_upstream`） | 依次 lock ethernet→ipv4→tcp→udp（同源唯一上游，缺省消歧）；上游缺失报「上游尚未」，重锁消息提示链式下游 | 四条入口共用编排，行为与合成协议测试一致 |
| 新鲜度（指纹 + 自动重克隆） | 锁定即记录 `upstream_fp`；测试断言 ipv4 指纹=ethernet 图指纹、tcp 指纹=ipv4 图指纹（多级链自底向上传递） | 直接可用，未重锁时图对象恒定（零重建开销路径验证于引擎单测） |
| 事件模型（ADR-004/005） | 单类多 kind（can/ethernet 先例）：`ipv4.packet`、`tcp.segment`+`tcp.flow`（i2c 双粒度先例的流级汇总变体）、`udp.datagram`；时间戳继承上游事件；8 个新错误码（`unsupported_version`/`ip_checksum`/`tcp_checksum`/`udp_checksum` + 复用 `truncated`/`length`）走 `errors` 字段，解码不断流 | `to_dict()` schema 校验全量通过（集成测试对每个事件逐一调用） |
| 呈现注册表（ADR-013） | 三族 CSV 专有列用 `ip_/tcp_/udp_` 前缀保证并集独特（9+8+5 列）；tcp detail 附 payload ASCII；preview_kinds 各族登记 | 并集按字典序插入 i3c 与 jtag 之间（ipv4）、swd 与 uart 之间（tcp/udp） |
| 载荷提取（ADR-016） | 三目录各注册 family 提取器取 `payload` 字节——应用层字段规格可继续下切 | 冒烟通过（`split_one` 路径经 payload 测试覆盖） |
| 参数路由（ADR-021） | 唯一非平凡参数 tcp `flows`（bool，流汇总开关）挂在节点 PARAMS 即自动可配；ipv4/udp PARAMS 为空 dict（契约只要求 Mapping，合法） | lock 白名单=PARAMS+`{upstream}_source`，未知参数照常拒绝 |
| 编码器惯例 | 字节层合成（非波形）：`encode_ipv4/encode_tcp/encode_udp` 产出字节串，由测试组合 `encode_ethernet` 公开 API 组帧——**编码方向分层组合**，与解码链对称 | 校验和正确计算 + 注入参数（`checksum_error`/`mf/frag_offset`/`total_len`/`length_delta`/`checksum_zero`）即错误样本制造器 |

## 3. 引擎缺口

**解码主路径无缺口**：三个协议目录 + 两个测试文件之外，产品代码零改动——
ADR-027 的「一个字段挂链」承诺兑现。命中的缺口如下（均未改引擎，只报告）：

### 3.1 能力目录对链式绑定泄漏 slicer 参数（本轮新发现，最重要）

- **现象**：`protocol_catalog()` 为 ipv4/tcp/udp 列出 `threshold/hysteresis/names`
  三个参数（模拟源切片参数）。但链式协议永不建 slicer 节点：数字源上
  `lock_protocol` 会拒绝它们（目录承诺 ≠ lock 行为）；模拟源上 lock 反而**接受**
  它们（`allowed` 在 `cap.digital is None` 时并入 slicer PARAMS），参数随锁
  持久化却无任何节点可路由——静默惰性配置。
- **根因**：`decode/capabilities.py` 的 `protocol_capabilities()` 对一切非
  `analog_direct` 绑定无条件并入 slicer 参数；`app/services.py` 的 allowed
  集合同样只排除 `analog_direct`，未排除 `upstream`。两处都是「链式绑定」
  这一新形状加入前写下的合理代码。
- **临时 workaround**：协议侧无能为力（目录与 lock 都是引擎函数）；README
  参数表只声明真实参数，依赖用户不使用目录里的死参数。
- **建议引擎改动**（一行 ×2，API 不变）：`capabilities.py` 与 `services.py`
  的 slicer 参数并入条件从 `not binding.analog_direct` 收紧为
  `not binding.analog_direct and not binding.upstream`（链式协议是纯事件
  消费者，与 slicer 几何不相交）；同时给「模拟源上的链式锁」补一条
  lock 期报错或文档说明（当前链式锁在模拟源上能锁成功但永不消费波形）。

### 3.2 「零外部改动」仍被登记型清单测试打破（与 B/C 轮同源，再次印证）

- **现象**：新增协议后 `test_plugin_contracts.py`（协议清单）、
  `test_runtime_capabilities.py`（能力矩阵集合）、`test_presentation.py`
  （协议清单、CSV 列并集全文、preview kinds 并集全文）共 3 文件 5 处断言红。
- **根因**：同 ethernet 适配度报告 §3.1——守护「并集序=字典序」的回归测试
  选择了全量字面量而非派生断言；每加一个协议必改。
- **本次处理**：机械插入 `ipv4/tcp/udp`（含两处我自己的排序失误：
  `i3c < ipv4 < jtag`、`uart < udp < uplink` 的字典序细节，插入时才显式化），
  语义零改动，commit message 披露（ethernet/a429 agent 同款先例）。
- **建议**：维持 ethernet 轮建议——清单改派生断言 + 列并集改「不变量式 +
  生成式快照」；多 agent 并行时这是最大的无谓合并冲突面。

### 3.3 CSV 专有列撞名无注册期防护（B 轮已报，本轮以命名纪律规避）

三目录列名统一 `ip_/tcp_/udp_` 前缀（先 grep 全部既有列确认 `flags`/`data`/
`ack` 等短名已被 sdio/swd 占用）。「先到先得静默让位」仍是运行期才暴露的
坑，维持 B 轮的注册期校验建议。

### 3.4 非缺口但值得记录的机制观察（ADR-027 可用性证据）

- **多级链节点 id 嵌套前缀**（`up_up_…`）：`inspect_graph` 输出可读但长；
  与扇入 `ul_` 嵌套同性质，ADR-027 已声明，不建议改。
- **同一上游双重求值**：ipv4 在自己锁与 tcp/udp 链内各求值一次（缓存按锁
  键隔离）——12 帧样本无感；大采集 + 长链时是已知成本，ADR-027 已声明。
- **上游消歧参数物化**（`params["ipv4_source"]="cap1|ipv4"`）：档案序列化/
  参数重建/指纹三处共用一份引用，实测 profile 往返语义与引擎单测一致，
  协议侧零参与——设计干净。
- **MCP 渐进式暴露**：链式协议在 import 期注册即自动进协议枚举（合成协议
  测试需要 hack enum 是因为它们测试期才注册），真实协议无此问题。

## 4. 架构清晰度评价

- **目录契约够用且分层链零特殊件**：六件套模板原样套用；与波形协议唯一
  的差异是 `INPUTS={"in": "events"}` + binding `roles` 全空 + README 写清
  上游事件契约表（kind/分路字段/时间戳继承）。「协议间只经事件字段耦合」
  的约束在实现上自然成立——ipv4 读 `ethertype/payload`，tcp/udp 读
  `protocol/src/dst/payload`，没有任何跨目录 import（校验和、点分地址解析
  等小工具在目录内自带，`can` 的「encode 从 decode import CRC」先例在目录
  内沿用）。
- **文档自足度高**：docs/44 §0 决策表 + ADR-027 两份材料覆盖了全部决策
  （链形状、分路语义、新鲜度、序列化）；唯一需要翻 `app/services.py` 才
  确认的是「注入别名继承上游锁」对协议侧完全透明（实测确实透明）。
- **卡壳点（均为协议实现细节，非架构问题）**：
  1. 校验和的编码/验证对偶写过一次反：TCP/UDP 伪头校验和「按 0 域计算值
     == 0」与「全量 fold == 0xFFFF」两种写法在同函数混用导致首跑全判负；
     UDP 还叠加 RFC 768 的「0→0xFFFF 回写」规则（校验和禁用 0x0000）。
     教训：同一目录内 encode/decode 共用一个原语并写明两种用法（本实现
     最终形态：`pseudo_checksum`（编码）与 `pseudo_fold`（验证，仅 UDP
     分立））。
  2. 「错误级联」语义需要主动设计：UDP 长度值参与伪头，坏长度连带校验和
     判负（与真实收端一致）；IP 头校验和只覆盖头，真实截断只会报
     `truncated` 不报校验和。两层各自的「物理正确行为」与直觉不同，
     README 均已显式成文。
- **与引擎先例的一致性收益明显**：错误注入走编码器参数（`fcs_error_at` 风格
  → dict 键 `checksum_error`）、单类多 kind、detail/CSV/preview 三件套、
  集成测试走 services 会话编排——没有一处需要发明新模式。

## 5. 测试结果摘要

- 全量 pytest：**769 passed, 7 skipped**（基线 741 + 28，跳过数不变）。
- `tests/integration/test_tcpip_chain.py`（12 用例，图路径）：
  `encode_ethernet` 组 12 帧 → save_kingst_csv → ingest → 链式锁定
  ethernet→ipv4→tcp/udp → run_decode。覆盖：四锁 chained 形状与
  `upstream_fp`/嵌套克隆断言；逐层头字段与 payload 字节无损（TCP 16B
  payload、UDP 17B payload 逐字节比对）；错误注入五连——IP 头校验和错
  （上层不受污染）、TCP 校验和错、UDP 长度错（伪头连带判负）、IPv4 分片
  首片 MF=1（如实报告不重组，TCP 头照常解出）、ICMP=1 分路丢弃且
  ipv4 层计数可见；tcp.flow 聚合（5 流、方向四元组、重传 seq 回退=1）；
  全事件 `to_dict()` 过 schema；链式报告 CSV 导出 + 时序图渲染冒烟。
- `tests/property/test_tcpip_roundtrip.py`（16 用例，字节层）：IP1–IP6 /
  TC1–TC5 / UD1–UD4 / X1——随机矩阵 ×3 种子（地址 0.0.0.0/255.255.255.255
  全交叉、端口 0/1/65535、seq/ack u32 边界、IP/TCP options 边界、掺边界
  字节随机负载）、分片/校验和/长度/version≠4 注入、伪头地址错位负样本、
  tcp.flow 可关、kind+协议号双维分路锚点。
- 完工自检：`import decodehub.decode` 启动期无错；`protocol_catalog()` 出现
  ipv4/tcp/udp 且 `upstream` 依赖正确（ethernet→None、ipv4→ethernet、
  tcp/udp→ipv4）；三族 CSV 专有列（`ip_*` 9、`tcp_*` 8、`udp_*` 5）全并集
  独特。
- 提交：`f649e9a` ipv4 / `27106c8` tcp / `ec9a452` udp / `8407147` 集成测试 /
  `00e123f` 属性测试（含 ipv4 decode 补丁与 UDP README 语义对齐）/
  `ecbe16c` 登记同步。

## 6. 遗留问题

1. §3.1 slicer 参数泄漏与 §3.2 清单测试派生化：待统筹者统一裁决引擎侧修改。
2. tcp.flow 重传检测是「seq 小于流内已见最大值」启发式（不追窗口、不重组
   乱序），README 已声明；IP 分片不重组（设计边界）。
3. 链式锁在**模拟源**上的行为（无 slicer 可建）属引擎语义空白，见 §3.1
   建议的第二句。
4. 本轮未覆盖：真实链的 profile/`decodehub.toml` 链序序列化实测（引擎合成
   协议单测已覆盖同一代码路径）。
