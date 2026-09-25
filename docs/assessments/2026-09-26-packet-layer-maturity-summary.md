# 报文层扩展 · 解析器成熟度评估总结（2026-09-26）

> 本文是多 agent 并行验证轮的统筹总结。实验设计：用 4 组报文层协议场景
> （Ethernet 10BASE-T / ARINC 429 / TCP-IP 分层链 / SMBus 分层链）+ 1 个引擎升级
> （ADR-027 分层解码链）检验解码引擎（"报文解析器"）的设计成熟度。全部开发由
> 6 个子 agent 在独立 git worktree 并行完成（另有同仓并行会话的 6 个协议
> usb11/mdio/lin/onewire/ws2812/sent，不在本文范围）。逐协议细节见同目录各
> `*-parser-fit.md`。

## 结论（TL;DR）

**解析器总体经受住了检验：四种新报文形状中三种完全零引擎改动落地；唯一结构性缺口
（跨协议分层）由 ADR-027 一次补齐后，两条不同上游的链（ethernet→ipv4→{tcp,udp} 与
i2c→smbus）均零引擎改动接入。** 架构保持清晰：一协议一目录、事件即发布语言、错误即
字段。本轮后集成基线 **793 passed, 7 skipped**（实验开始时 556）。

## 逐场景验证结果

| 场景 | 检验的解析器能力 | 结果 | 引擎改动 |
|---|---|---|---|
| Ethernet 10BASE-T（Manchester 双相） | 无时钟线码（新轴）、帧定界、FCS、payload 提取 | ✅ 567→全绿，零引擎改动 | 无 |
| ARINC 429（gap 定界、无同步字） | 静默间隔定界（新轴）、三态差分、位序反转、奇校验 | ✅ 581→全绿，零引擎改动 | 无（协议内 workaround，见缺口 ①） |
| ADR-027 分层链引擎升级 | events→events 节点、链式锁定/新鲜度/序列化 | ✅ 741，+27 引擎单测 | 本轮唯一引擎任务 |
| TCP/IP 链（ethernet→ipv4→{tcp,udp}） | 分层解析、逐层校验和、端口分路 | ✅ 769，零引擎改动 | 无 |
| SMBus 链（i2c→smbus） | 分层机制通用性（第二种上游形状） | ✅ 757，零引擎改动 | 无 |

关键判据：**「一协议一目录、其余零改动」（ADR-026）在数字/切片/模拟直达/扇入/分层五种
图形状上都成立**；「事件=发布语言、错误=事件字段、跳变驱动」三条不变量没有出现例外。

## 发现的引擎缺口与处置

| # | 缺口 | 来源 | 处置 |
|---|---|---|---|
| ① | 多线**同刻跳变**的原子性：`edge_stream` 拆单通道流产生零时长幻影中间态 | a429 | 协议内 8 行 workaround；引擎 API 草案 `edge_stream_joint(names)` **待派** |
| ② | 链式绑定的能力目录/lock 路由**泄漏 slicer 参数** | tcpip+smbus 共同发现 | ✅ 已修（`fix/parser-gaps`） |
| ③ | 登记清单测试 3 文件字面量断言，打破「零外部改动」承诺 | ethernet 首报，a429/tcpip/smbus 复证 | ✅ 已修：派生式交叉断言 + 假协议自证「新增协议零测试改动」 |
| ④ | CSV 专有列撞名先到先得静默让位 | ethernet | ✅ 已修：注册期报错 + `shared_csv_columns` 显式共用声明 |
| ⑤ | docs/44 缺 `register_error_codes` 契约 | ethernet | ✅ 已修（文档） |
| ⑥ | `i2c.transfer` 为字节级摘要，无 write/read 相位边界 → smbus 组合事务有原理性歧义类（count=1 不可判别） | smbus | **提案待裁**：给 `i2c.transfer` 加法字段 `sr_byte_index`（向后兼容） |
| ⑦ | 桥接协议形状（upstream × 通道角色并存）未建模 | core（设计期裁决） | YAGNI 显式拒绝，有真实协议再议 |

## 下轮候选（按价值排序）

1. 缺口 ① `edge_stream_joint` 引擎 API（双线协议普惠）；
2. 缺口 ⑥ `sr_byte_index`（关闭 smbus 唯一歧义类）；
3. 真实波形样本回归（本轮全部为合成往返；可复用采集适配器接真机导出）；
4. 更多报文层：SPDIF（biphase-mark + 块结构）、MIL-STD-1553B、Modbus RTU（uart→modbus 第三条链）、ARINC 429 序列/PPS 文件级解析。
（USB/MDIO/LIN/1-Wire/SENT/WS2812 已由并行会话覆盖。）

## 统筹过程记录

worktree 布局、任务书与合并顺序见 `docs/plans/2026-09-26-packet-layer-expansion.md`；
中途一次选题避让（并行会话先占 usb11/mdio 等 6 题）、一次引擎 agent 限流重试、
一次合并冲突遗留（CHANGELOG 标记）修复，均如实记录在 git history。
