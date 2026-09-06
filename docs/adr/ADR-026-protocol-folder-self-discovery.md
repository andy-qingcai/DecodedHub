# ADR-026: 协议目录自描述（零外部改动的插件发现）

日期: 2026-09-06
状态: 已接受
关联: ADR-012（协议模块结构）、ADR-013（呈现注册表）、ADR-014（协议绑定）、ADR-016（payload 字段规格）、ADR-021（参数路由派生）

## 背景

ADR-012 起，协议实现已按"一协议一目录"组织（decode/encode/binding/present/README），
但**新增一个协议仍需修改四个引擎文件**，属于典型的散弹式修改（shotgun surgery）：

1. `decode/plugins.py` — `BUILTIN_PLUGINS` 手工元组登记描述符；
2. `decode/events.py` — 协议事件数据类集中在核心发布语言文件；
3. `decode/synth.py` — 各协议编码器的兼容再导出清单；
4. `decode/__init__.py` — 协议事件类导出与 `__all__`；
5. `decode/protocols/__init__.py` — `__all__` 包名清单；
6. `decode/fields.py` — 内置 payload 提取器表（ADR-016 钩子已预留但未迁移）。

这些清单彼此必须人工保持一致，漏改任一处即启动期报错或功能静默缺失。

## 决策

**目录即插件**：`plugins.py` 用 `pkgutil` 扫描 `decodehub.decode.protocols` 下
每个子包，读取其 `PLUGIN`（`PluginDescriptor`）完成发现（按协议名字典序，
跨平台确定序）。新增协议 = 新建 `protocols/<p>/` 自描述目录，**其余文件零改动**。

目录契约（全部可选件按需）：

```
protocols/<p>/
├── __init__.py   # 导入各件完成注册 + PLUGIN = PluginDescriptor(protocol, module=__name__, node_type="<p>_decode")
├── decode.py     # 解码节点（@register，节点契约）
├── events.py     # 协议事件数据类（继承核心 DecodedEvent）
├── encode.py     # 合成编码器
├── binding.py    # ProtocolBinding（ADR-014）
├── present.py    # Presentation（ADR-013）
├── payload.py    # 载荷提取器 register_payload_extractor（ADR-016；可选）
└── README.md     # 编解码原理
```

配套调整：

- **事件类型迁址**：各 `<P>Event` 移入 `protocols/<p>/events.py`；核心 `events.py`
  只留 `DecodedEvent`/`DecodeReport`。旧导入路径
  （`decodehub.decode.events.UartEvent`、`decodehub.decode.UartEvent`）经模块
  `__getattr__` 惰性转发，对既有调用方（含测试、外部脚本）保持可用，且新协议
  自动可达。
- **synth 兼容门面惰性化**：`encode_<protocol>` 经 `synth.__getattr__` 转发到
  `protocols/<p>/encode.py`，删除静态再导出清单。
- **payload 提取器迁址**：内置五个提取器移入各协议 `payload.py`（完成 ADR-016
  预留的"协议侧五件套迁移"）；`fields.py` 注册表初始为空，`_bits_to_bytes`
  转公共 `bits_to_bytes`。
- **`BUILTIN_PLUGINS` 保留为派生值**（惰性计算并缓存），兼容旧导出名；
  外部包 entry point（`decodehub.protocols`）与 `PLUGIN_API_VERSION="1"` 不变，
  外部发行包不受影响。
- **CSV/呈现并集列序与注册顺序解耦**（ADR-013 契约修订）：`all_presentations()`
  改为按协议名字典序返回、`fields` 恒在尾——顺序从"注册序（含包间导入链的
  涌现序）"变为"协议名的纯函数"。新增协议族的专有列在其字典序位置插入。

## 后果

正面：
- 新增协议的修改面收敛为**一个目录**，消灭散弹式修改；结构性契约测试
  （`test_plugin_contracts.py`）守护"发现 == 目录扫描"这一不变量。
- 列序、加载序不再依赖人工清单与导入链顺序，消除一类"清单漂移"缺陷。
- 协议目录真正自描述：原理文档、事件、编码、绑定、呈现、载荷提取同处一地。

负面 / 代价：
- CSV 事件导出的**列顺序变化**（字典序替代旧注册序）：按列名消费的下游不受
  影响，按位置解析的外部脚本需一次性适配。
- 魔法登录（`__getattr__` 惰性转发）弱化静态可查性——IDE 跳转对转发的
  协议符号不再直接命中；以 `dir()` 与文档补偿。
- 目录名即插件载体：`protocols/` 下新增**任何**带 `__init__.py` 的子包都必须
  提供 `PLUGIN` 描述符（缺失在发现期报错），辅助模块须用 `_` 前缀或模块形式。

## 与既有 ADR 的关系

- ADR-012"一协议一目录"的完成态：目录从"实现约定"升级为"发现单元"。
- ADR-013 的"新族列追加在尾"修订为"按协议名字典序插入、fields 恒在尾"。
- ADR-016 预留的 payload 提取器协议侧迁移落地。
- ADR-021 之后参数路由本就派生自 `Node.PARAMS`，本 ADR 不影响。
