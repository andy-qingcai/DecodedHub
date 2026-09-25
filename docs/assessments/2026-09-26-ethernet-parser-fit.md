# 解析器适配度报告：Ethernet 10BASE-T（任务 B，2026-09-26）

> 协议目录 `src/decodehub/decode/protocols/ethernet/`，分支 `feat/ethernet-decoder`。
> 本报告是「报文层协议扩展验证解析器设计成熟度」的以太网侧证据。

## 1. 场景与协议形状

从 TD+/TD− 数字差分对被动解码 10BASE-T（10 Mbit/s）Manchester 编码 MAC 帧：
**无时钟线的双相线码 + 差分包络定界 + 前导码/SFD 同步 + 变长字节帧 + CRC-32
尾部校验 + 字节 payload 提取**，是 13 个既有协议里第一个「双通道差分恢复单
逻辑信号」「双相码」「尾部 FCS」三种形状的组合样本。

## 2. 用到的引擎能力清单（全部一次通过，未改任何引擎文件）

| 能力 | 用法 | 结果 |
|---|---|---|
| 数字跳变流路径（`INPUTS={"in":"digital"}`） | 节点直吃 DigitalWave，双通道 `edge_stream`/`level_at` 合成差分包络 | 直接可用 |
| 节点注册与契约（`@register` + `PARAMS`） | `Param("str")`×2 + `Param("enum", choices=("10m",))`，每项附 doc | 启动期契约校验通过；能力目录参数文案自动派生 |
| 协议绑定（ADR-014） | `roles=("tdp","tdm")` + 自定义 `role_aliases`（td+/tx+ 等词表）+ `needs={"min_digital":2}` | `protocol_catalog()` 出现 ethernet，roles/params/hint 全自动 |
| 事件模型（ADR-004） | 单类多 kind（CAN 先例）：`ethernet.frame`/`ethernet.warn` 共用 `EthernetEvent`；7 个错误码全走 `errors` 字段 | `to_dict()` schema 校验一次通过（`event_fields` 声明契约） |
| 错误码注册（`register_error_codes`） | fcs/runt/giant/alignment/code-violation/length 六个新码 | 生效；但见 §4 卡壳点 3 |
| 呈现注册表（ADR-013） | kind 中文名（`以太网帧`）、CSV 专有列 8 个（并集内独特已核对）、preview_kinds | 表格/CSV/preview 正常，并集按字典序插入 emmc 与 i2c 之间 |
| 载荷提取（ADR-016） | `register_payload_extractor("ethernet", …)` 取 frame.payload 字节 | 为任务 E 分层链（ethernet→ipv4）挂载点就绪；`split_one` 冒烟通过 |
| 编码器惯例 | 电平段展开→`DigitalWave.from_segments` 压缩；扰动参数（jitter/drift/IFG/前导码/FCS/runt/对齐位注入） | 往返测试对成立 |
| 测试基建 | 共享 venv + conftest 的 sys.path 前插；未 pip install | 全量 pytest 直接跑通 |

## 3. 引擎缺口

**引擎解码主路径无缺口**：建图所需的一切（节点/绑定/参数路由/事件/呈现/
payload）都能在协议目录内自描述完成，零引擎改动。命中的缺口全部在
**「注册周边的一致性防护」层**：

### 3.1 「零外部改动」被 5 处硬编码测试断言打破（协调性缺口，最重要）

- **现象**：产品代码确实零改动（ADR-026 成立），但新增协议后 3 个单测
  5 处断言红：`test_plugin_contracts.py`（load_plugins 协议清单）、
  `test_presentation.py`（协议清单、CSV 列并集全文、preview kinds 并集全文）、
  `test_runtime_capabilities.py`(能力矩阵协议集合)。
- **根因**：这些测试为守护「并集序 = 字典序」等回归，选择了**全量字面量**
  断言而非从注册表派生——每加一个协议都要机械改 3 个文件 5 处。多 agent
  并行时（a429 同轮、后续 ipv4/tcp/udp/smbus）这是必然的合并冲突源，且
  「改测试清单」不在协议 agent 的允许文件清单内，职责模糊。
- **本次处理**：机械把 `ethernet` 插入 3 个文件的 5 处字面量（排序位次
  emmc→ethernet→i2c），并在 commit message 披露。语义零改动。
- **建议引擎/测试侧改动**：
  1. `test_plugin_contracts.py` 与 `test_runtime_capabilities.py` 的协议集合
     改为派生断言（目录扫描结果 vs `load_plugins()` 已有此形状，直接删除
     字面量集合即可）；
  2. `test_presentation.py` 的 CSV 列并集改为**不变量式**：`len(cols) == 基础列
     + Σ 各协议专有列 − 跨协议重名`，外加「每协议列名全局唯一」的注册期断言；
     当前顺序守护可降级为一份生成式快照（`--regen` 更新），冲突面归零。

### 3.2 CSV 专有列撞名无注册期防护

- **现象**：docs/44 附A 已记载「CSV 某列恒为空 = 与先注册协议撞车（先到先得
  去重）」是头号坑，但 `register_presentation` 不检测跨协议重名；新协议作者
  只能靠人工 grep 全部既有列名（我 grep 了全部 present.py 才敢命名
  `eth_data_hex` 这类带前缀的列）。
- **根因**：ADR-013 的去重语义是「先到先得静默让位」，注册表没有全局视图
  校验，冲突被推迟到运行期表现为静默空列。
- **本次处理**：协议侧 workaround——列名全部带协议语义前缀（etype/vid 除外，
  已核对全库无重名）。
- **建议引擎改动**（一行级）：`register_presentation` 内对 `csv_columns` 列名
  与已注册协议做跨族查重，冲突即 `ValueError`（或至少 `logging.warning`）。
  语义上「撞名静默让位」不保护任何人——后注册方的列静默为空只会制造疑难杂症。

### 3.3 `register_error_codes` 在 docs/44 缺席（文档缺口，非引擎缺陷）

- **现象**：新错误码若不调 `register_error_codes`，事件 `to_dict()` 抛
  「未知事件错误码」——这个前置要求在 docs/44 §2.1 只写了「错误码自拟…在
  README 成表」，API 本身只在 CAN/i2s 等既有协议源码里可见。我是读
  `schema.py` 才确认调用点。
- **建议**：docs/44 §2.1 增一句「新错误码须在 decode.py 顶部
  `register_error_codes({...})`（词表校验防拼写错）」，并在 §2.8 导入顺序
  模板中体现。文档改动，一行。

### 3.4 其余

无。Manchester 位时钟恢复、变长帧、尾部 CRC、包络定界、VLAN/LLC 分支、
双通道差分全部在协议目录内解决，未触碰引擎；任务 D 的分层链（upstream
绑定）本协议无需直接消费——payload 提取器 + frame.payload 字段已构成
任务 E 需要的全部挂载面。

## 4. 架构清晰度评价

**总体：成熟。**「一协议一目录」的逐件契约可以直接照抄，六件套 + 命名铁律
+ docs/44 的模板让整个插件在半天内成形；启动期校验（缺件即报错）把漏写
问题全部挡在 import 时，开发体验接近「填空题」。以下是按序卡壳点（均已
解决，供引擎侧改进参考）：

1. **协议算法层最深的坑是自己的，不是引擎的**：半位时钟恢复用「间隔 <
   1.5×min 的群体中值」估计 T2 后，若位计数 = duration/T2 全局相除，
   T2 中位数 ±0.1% 的估计噪声在 1500B 帧（1.2 万位）上放大成 ±1 位，恰好
   在 round 边界丢末位（jitter 0.05 UI 即触发）。修复：位计数改为**逐位
   行走的实际收敛数**（拟合式终止：该位后半放不进包络即止），T2 只用于
   每步 ±0.5·T2 的容差匹配，误差不累积。这是「锚定推进」范式在双相码上的
   必要变体，建议 docs/44 §2.2 的「等值位连发无沿可同步时用锚定推进」补一句：
   **位计数同理不要全局相除**。
2. ** Manchester 极性惯例**两派对立（G.E. Thomas vs IEEE 802.3，检索确认
   802.3 为「位中 低→高 = 1」且文献仍有混用）——计划书「编码器/解码器自洽
   + README 声明」的裁决是务实的，已照办；往返测试兜底有效。
3. **语义双关点：`padded`**。EtherType 帧的填充在 L2 原理上不可判定
   （≥64B 的帧负载恒 ≥46），只有 LLC 长度域能暴露填充。最终语义：LLC 按
   声明长度剔除并标 `padded`；EtherType 帧负载原样携带、`padded` 恒 False，
   裁剪交上层长度字段——这正是任务 E 链上 ipv4 用总长裁剪的挂载契约，
   已在 README 事件小节成文。
4. **文档自足性扣分点**（§3.3 的 register_error_codes + §4.1 的位计数告诫，
   均为 docs/44 一句话级别的补充）。
5. **并行开发体验**：worktree 隔离 + 「只在矩阵末尾加行」的登记约定有效；
   但 §3.1 的 5 处测试字面量使「零冲突合并」承诺落空——这是本轮对统筹者
   最有价值的一条反馈。

## 5. 测试结果摘要

- 新增 `tests/property/test_ethernet_roundtrip.py` **11 用例**（矩阵
  ET1–ET11，登记 docs/60-testing.md 末尾）：随机往返矩阵（Eth-II/LLC/VLAN ×
  随机负载 0–1500B × 广播/组播/单播 × ifg/钟差）、边界负载形态（全 0xFF /
  全 0x55 近全交替 / 1500B 最大帧恰不 giant）、VLAN tag 解析、padding 语义、
  FCS/runt/alignment 逐帧注入恢复、IFG 扰动与前导码缺损（56→0 位）同步恢复、
  抖动 0.05–0.15 UI × 钟差 ±2%、配置错误 fail fast、探头对调诚实失败。
- **全量 pytest：567 passed, 7 skipped**（基线 556 passed, 7 skipped；
  增量恰为本协议 11 例，零回归），13.5 s。
- 完工自检：`import decodehub.decode` 启动期无错；`protocol_catalog()` 含
  ethernet（roles/params/hint 派生正确）；事件 `to_dict()` 过 schema；CSV
  专有列 8 个全并集独特；4×1518B 帧 jitter+drift 解码 ~49 ms（性能无虞）。
- 超出允许清单的改动仅为 §3.1 所列 3 个测试文件的清单字面量同步（机械、
  已披露），供统筹者合并裁决。
