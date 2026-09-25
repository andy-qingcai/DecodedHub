# 44 · 解码器编写指南（新增协议 = 一个目录）

面向**协议作者**：拿到一份协议/芯片手册，如何把它落地为 DecodeHub 的完整解码插件。
目标不变量（ADR-026）：**只新建 `decode/protocols/<proto>/` 目录，其余文件零改动**——
插件发现、参数路由（ADR-021）、能力矩阵、呈现、载荷提取全部自动派生；结构契约测试
（`tests/unit/test_plugin_contracts.py`）守护该不变量，写漏任何必备件都在**启动期**报错。

参考实现由简到繁：`uart`（数字单线，最简）→ `i2c`（细粒度 + 传输级汇总双事件）→
`spi`（多线 require_any）→ `i3c` / `avsbus`（无 payload 提取需求）→
`uplink`（模拟直达 + 预条件节点，ADR-010）→ `downlink`（上行锚扇入，ADR-011）。
要写**分层链协议**（纯事件消费者，如将来的 ipv4/smbus）时先读
[ADR-027](adr/ADR-027-layered-decode.md)：`binding.upstream` 一个字段即可挂上
任意上游协议的事件流（含测试期合成协议，无引擎改动）。
写任何一个文件前，先找一个最接近的参考实现对照。

## 0. 动手前：五个决策

| 决策 | 选项 | 声明位置 |
|---|---|---|
| 解码路径 | **数字跳变流**（slicer 不参与，`in: digital`）；**切片路径**（模拟源经 slicer 阈值化，节点照吃 digital）；**模拟直达**（节点自带前处理，只接受模拟源，ADR-010）；**分层链**（纯事件消费者，`in: events`，ADR-027） | `binding.needs` / `binding.analog_direct` / `binding.upstream`（+ `precond_node_type`） |
| 事件粒度 | 只出帧级；或**细粒度 + 传输级汇总**双轨（i2c 先例：start/addr/data 供绘图标注，`i2c.transfer` 供表格） | `decode.py` + `present.kind_cn`/`preview_kinds` |
| 是否扇入 | 解码需要**另一协议的事件做锚**（如 downlink 锚 uplink 帧网格）：`requires_sync="uplink"`，图模板自动克隆锚协议子图；锚点解析/同触发校验是应用层编排，协议侧不用管 | `binding.requires_sync` |
| 是否分层 | 解码**只消费另一协议的事件流**（如 ipv4 消费 ethernet.frame 的 payload、smbus 消费 i2c.transfer）：`upstream="ethernet"`——图模板克隆上游锁整图、其汇 `events` 直连本协议节点；上游必须同源先锁（锁定/新鲜度/序列化语义见 ADR-027）。与扇入互斥：扇入事件是辅助锚（节点另有波形输入），分层事件是数据本体（节点无通道） | `binding.upstream` |
| 载荷提取 | 事件要接字段规格引擎（docs/43）才需要；i3c/avsbus 没有就没有 | `payload.py`（可选件） |

## 1. 目录骨架

```
decode/protocols/<proto>/
├── __init__.py   # 必备：导入各件完成注册 + PLUGIN 描述符（发现的唯一入口）
├── decode.py     # 必备：解码节点（@register；图的核心消费端）
├── events.py     # 必备：协议事件数据类（继承核心 DecodedEvent）
├── encode.py     # 必备：合成编码器（往返测试的编码方向）
├── binding.py    # 必备：协议绑定（角色/需求/路径声明，ADR-014）
├── present.py    # 必备：呈现约定（中文名/内容列/CSV 专有列，ADR-013）
├── payload.py    # 可选：载荷提取器（ADR-016 钩子；无需求不建此文件）
├── README.md     # 必备：编解码原理（§2.7 六小节）
└── (辅助模块)    # dsss.py / dpsk.py 等 DSP；辅助模块若做成子包必须 `_` 前缀
```

命名强约定：**目录名 = 协议名**，`kind` 前缀 = `PLUGIN.protocol` =
`binding.protocol` = `present.protocol` = payload 注册的 `family`——呈现按
`kind.split(".")[0]` 匹配族，五处不一致是头号隐患（呈现静默 fallback 为原文）。

## 2. 逐件契约与模板

以下以虚构协议 `myproto`（单线数字）为例，模板可直接复制改名。

### 2.1 `events.py` — 事件类型

继承 `DecodedEvent`；**解码错误是事件字段而非异常**（ADR-004）；`kind` 一律
`<proto>.<名>`（帧级建议 `<proto>.frame`，告警 `<proto>.warn`）。

```python
"""Myproto 事件类型。"""
from __future__ import annotations

from dataclasses import dataclass, field

from ...events import DecodedEvent


@dataclass
class MyprotoEvent(DecodedEvent):
    value: int = 0
    bits: list[int] = field(default_factory=list)
```

- 基座字段：`kind / t_start / t_end / label / errors / ann_class`。`ann_class`
  词表：`start / stop / data / ack / warn / err`（渲染提示）。
- 扩展字段的**发布契约**由 `present.event_fields` 声明（§2.5）——`to_dict()`
  的 schema 校验按它放行，漏声明会在事件序列化时报错。
- 事件必须**全局时间有序**（Saleae 不变量）；`t_start/t_end` 用真实秒。
- 错误码自拟（`"parity"`/`"framing"`/`"truncated"`/`"nack"`…风格），在 README
  事件小节成表。
- **新错误码必须先注册**：在 `decode.py` 模块顶层调
  `register_error_codes({...})`（自 `...schema` 导入；随 §2.8 导入链在启动期
  执行，mdio/can/a429 先例）：

  ```python
  from ...schema import register_error_codes

  register_error_codes({"myproto-oddity", "myproto-overflow"})
  ```

  词表校验防拼写错。**不注册的后果**：携带该码的事件 `to_dict()` 抛
  「未知事件错误码」——发布语言（ADR-004）只认已注册码，拼错在序列化/
  导出期即暴露而非静默丢字段。README 错误码表应与注册集一一对应；
  通用码（`nack`/`parity`/`framing`/`truncated`/`crc`/`no-address` 等）
  已在引擎基础词表内，无需重复注册。

### 2.2 `decode.py` — 解码节点

节点契约（`contracts.validate_node_contract` 在注册与加载期强制）：
`TYPE`（非空 str）+ `INPUTS`/`OUTPUTS`（str→str 端口类型映射）+ `PARAMS`
（Mapping）+ `run(inputs, params)`。端口类型词表：`capture / digital / analog /
events / scalar`，**严格相等**才可连边。

```python
"""Myproto 解码器（原理见同目录 README.md）。"""
from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import MyprotoEvent
from ...graph import Param
from ...registry import register


@register
class MyprotoDecodeNode:
    TYPE = "myproto_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "rx": Param("str", default="", doc="数据通道名（空 = 第一个通道）"),
        "baud": Param("float_pos", default=115200.0, doc="位速率 Hz"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        rx = params["rx"] or wave.channels[0]
        if rx not in wave.channels:
            raise ValueError(f"通道 {rx!r} 不存在；可用: {list(wave.channels)}")
        events: list[MyprotoEvent] = []
        # …跳变驱动解码（edge_stream/level_at），不重采样（ADR-005）…
        events.append(MyprotoEvent("myproto.frame", t0, t1, f"0x{value:02X}", value=value))
        return {"out": events}
```

硬规则：

- **`PARAMS` 每项必附 `doc`**——工具参数文案、能力矩阵、MCP 目录全部由它派生
  （ADR-014/021），新参数加进 `PARAMS` 即自动可配，无需任何白名单。
- `Param(kind, default, ...)` 的 `kind` 词表：`any|float|int|bool|str|enum|
  float_auto|str_list|int_range|float_pos|hexint|bits|float_list`，可带
  `choices / lo / hi / required`。
- **纯函数**：禁止文件 I/O、全局状态、随机数（ADR-002）；`raise` 保留给**配置
  错误/不可工作的输入**（通道不存在、参数非法——fail fast，图求值报 NodeError）；
  **信号级缺陷**（parity/framing/truncated/nack）必须是事件字段，解码不中断，
  恢复点显式（如下一个候选沿）。
- 解码算法**跳变驱动**，不做重采样（ADR-005）；等值位连发无沿可同步时用锚定
  推进（uart 的锚定采样是范本）。

### 2.3 `encode.py` — 合成编码器

方向固定：**语义输入 → 波形**（`bytes/transactions → DigitalWave`），是往返
测试的编码端，也是 examples/冒烟的造数器。实现要点（uart/encode.py 范本）：
把位流展开为电平段、**仅记录变化沿**，经 `DigitalWave.from_segments` 压缩；
暴露扰动参数（`jitter_ui / drift_ppm / idle_bits / invert / noise`…）供测试
注入真实缺陷——翻转某参数即可制造错误样本（如改校验参数得 parity 错误帧）。

```python
def encode_myproto(frames: list[int], *, baud: float = 115200.0,
                   jitter_ui: float = 0.0, idle_bits: float = 1.0,
                   invert: bool = False) -> DigitalWave:
    """frames（每帧一个字节值）→ myproto 数字波形。"""
```

### 2.4 `binding.py` — 协议绑定（ADR-014）

声明"这个协议怎么建图、通道怎么映射、走哪条解码路径"。**必须在 `decode.py`
之后导入**（`register_binding` 校验节点已注册——`__init__.py` 模板已保证顺序）。

```python
"""Myproto 协议绑定（ADR-014）。"""
from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="myproto",
    node_type="myproto_decode",
    roles=("rx",),
    needs={"min_digital": 1},
    hint="一句话：协议形态 + 图路径（工具目录展示用）",
))
```

| 字段 | 语义 | 参考实现 |
|---|---|---|
| `roles` / `optional_roles` | 通道角色，声明顺序即自动映射顺序；后者可缺席 | uart `("rx",)`；spi `("clk","mosi","miso")` + `optional_roles=("cs",)` |
| `require_any` | 每组角色至少映射一个 | spi `(("mosi","miso"),)` |
| `needs` | `min_digital / min_analog` 源通道数下限 | uart `{"min_digital": 1}` |
| `role_aliases` | 缺省用核心 `ROLE_ALIASES`（rx/tx/scl/sda/clk/mosi/miso/cs） | 自定义词表时才填 |
| `analog_direct` + `precond_node_type` | 模拟直达（只接受模拟源）；可选预条件节点 | uplink |
| `requires_sync` | 扇入锚协议名，图模板自动克隆锚子图 | downlink `requires_sync="uplink"` |
| `upstream` | 分层链上游协议名：本协议是纯事件消费者（`roles/needs` 必须为空，与 `requires_sync`/`analog_direct` 互斥，注册期强制）；上游须同源先锁，`{upstream}_source` 参数消歧（自动进参数白名单与能力目录） | 将来 ipv4 `upstream="ethernet"`、smbus `upstream="i2c"`（ADR-027） |
| `role_param` | 角色名 → 节点参数名（缺省同名） | uplink `{"rx": "channel"}` |
| `tool_params_doc` | 节点参数之外的工具级参数文档 | downlink `uplink_source` |
| ~~`decoder_params` 等~~ | **已退役**（ADR-021 派生自 `PARAMS`）——新协议不要填 | — |

### 2.5 `present.py` — 呈现约定（ADR-013）

render/应用层只依赖本注册表与 `DecodedEvent` 基础字段。

```python
"""Myproto 呈现约定（ADR-013）。"""
from __future__ import annotations

from .events import MyprotoEvent
from ...presentation import Presentation, register_presentation


def _detail(ev: MyprotoEvent) -> str:
    return ev.label


register_presentation(Presentation(
    protocol="myproto",
    kind_cn={"myproto.frame": "MyProto", "myproto.warn": "MyProto!"},
    detail_fn=_detail,
    event_fields=("value", "bits"),
    csv_columns=(("myproto_value", lambda ev: ev.value),),  # 列名须全并集独特（撞名注册期报错）
    preview_kinds=("myproto.frame",),
))
```

- `protocol` = kind 族前缀；`event_fields` 是扩展字段发布契约（schema 校验）。
- `csv_columns`：(列名, 取值 fn)，行内只填本族列。**列名要在全并集内独特**
  （惯例：协议语义前缀；并集按协议名字典序插入、`fields` 三列恒在尾，
  ADR-026）——跨族撞名自注册期即报错（不再先到先得静默让位）；与他族
  **同语义**共用列（如 i2c/i3c 的 `read`、i2s/spi 的 `word_bits`）须在
  `shared_csv_columns` 显式声明，并集内仍只占一列。
- `plot_family`（默认 True）控制时序图画不画本族 span；`preview_kinds` 进
  run_decode 摘要。

### 2.6 `payload.py` — 载荷提取器（可选，ADR-016）

事件要接字段规格引擎（docs/43）才需要；没有就不建此文件。

```python
"""Myproto 载荷提取。"""
from __future__ import annotations

from ...events import DecodedEvent
from ...fields import bits_to_bytes, register_payload_extractor


def _payload(ev: DecodedEvent) -> bytes | None:
    bits = getattr(ev, "bits", None)
    return bits_to_bytes(bits) if bits else None


register_payload_extractor("myproto", _payload)
```

### 2.7 `README.md` — 编解码原理（必备六小节）

文档随代码走、同目录同评审（ADR-012）。对照 `uart/README.md` 的结构写：
**信号模型**（电平/帧结构/时序参数）→ **编码器**（位流→波形展开 + 扰动参数）→
**解码器**（算法步骤、采样/同步策略、错误恢复点）→ **参数**（一张表）→
**事件**（kind、字段、错误码表）→ **呈现约定**（表格/CSV/时序图/preview）。

### 2.8 `__init__.py` — 自描述入口

```python
"""Myproto 协议模块——自描述插件（ADR-026：本目录即全部，新增协议零外部改动）。"""

from ...plugins import PluginDescriptor

from .decode import MyprotoDecodeNode  # noqa: F401  @register 解码节点（须先于 binding）
from . import binding as _binding   # noqa: F401  注册 ProtocolBinding（ADR-014）
from . import present as _present   # noqa: F401  注册 Presentation（ADR-013）
from . import payload as _payload   # noqa: F401  注册载荷提取器（ADR-016；无则删此行）
from . import encode as _encode     # noqa: F401  合成编码（测试/样例造数据）
from .events import MyprotoEvent    # noqa: F401  协议事件（顶层经 __getattr__ 兼容可达）

PLUGIN = PluginDescriptor(protocol="myproto", module=__name__, node_type="myproto_decode")
```

`PLUGIN` 是目录扫描发现的唯一入口；`node_type` 必须与 binding 一致（加载期校验）。
导入顺序即注册顺序：**decode → binding → present → payload**。

## 3. 加载链与启动期校验

```
import decodehub.decode
  → load_plugins()
      → discover_builtin()   # pkgutil 扫描 protocols/ 子包，按目录名字典序
      → 逐包 import          # __init__ 触发 decode→binding→present→payload 注册
      → _validate_loaded()   # binding 存在？node_type 一致？presentation 存在？节点契约完整？
```

所有问题（重复协议名、API 版本不兼容、缺 PLUGIN、缺绑定/呈现、节点契约不全）
都在**启动期**报错，不会等到建图或解码。两个推论：

- `protocols/` 下新增任何子包都必须提供 `PLUGIN`；纯辅助模块用 `_` 前缀
  目录或平铺模块（如 `dsss.py`）。
- 历史/外部导入路径不受目录化影响：`decodehub.decode.events.MyprotoEvent`、
  `decodehub.decode.MyprotoEvent`、`decodehub.decode.synth.encode_myproto`
  经惰性转发自动可达（ADR-026）。

## 4. 测试与登记

| 层（docs/60-testing.md） | 要求 | 先例 |
|---|---|---|
| 往返属性测试 `tests/property/test_<p>_roundtrip.py` | 核心不变量 `decode(encode(x, cfg+扰动), cfg) == x`；参数矩阵 + 随机数据（边界字节 0x00/0x55/0xAA/0xFF…）；扰动（jitter/drift/noise）容差用例 | `test_uart_roundtrip.py`（矩阵 U1–U10） |
| 切片路径 | 数字协议补 analogify（+摆率/噪声）→ `SlicerNode` → 解码用例 | U10、`test_param_routing.py` |
| 错误注入 | 翻转编码参数制造 parity/framing 等缺陷，断言 `errors` 字段出现且解码不中断 | uart 奇偶用例 |
| 扇入协议 | 上/下行同采集、锚定槽位、跨帧用例 | `test_downlink.py` |
| 事件契约 | `event.to_dict()` 通过 schema 校验；`DecodeReport.to_json` 版本字段 | `test_event_schema.py` |

两件登记 + 一件免写：

- **登记** `docs/60-testing.md` 往返矩阵表：新协议加行（编号用协议首字母，
  如 U→uart、I2→i2c），写明每条用例的断言。
- **登记** README 顶部测试资产段（若引入可再分发波形，附来源/许可证/SHA-256）。
- **免写**：目录发现 == 目录扫描、六件套齐备、运行时契约完整这三条结构不变量
  由 `test_plugin_contracts.py` 自动覆盖，新协议天然被检。

## 5. 验收清单（PR 自检）

- [ ] `git status` 只有：新 `protocols/<proto>/` 目录 + 新测试文件 +
      `docs/60-testing.md` 矩阵行（**零其他源文件改动**）
- [ ] `pytest` 全绿；`python -c "import decodehub.decode"` 启动期无校验错误
- [ ] `capabilities.protocol_catalog()` 出现新协议（角色/参数/呈现自动派生）
- [ ] 事件 `to_dict()` 通过 schema 校验；错误码在 README 成表
- [ ] CSV 专有列名在并集内独特；表格中文名/preview 已注册
- [ ] README 六小节齐；`hint` 一句话可读
- [ ] 可选：协议客制图需要时投放 `render/contrib/<proto>.py`（ADR-022，另独立提交）

## 6. 外部发行包（不进本仓）

第三方协议无需进入 `protocols/` 目录，声明 entry point 即可
（`PLUGIN_API_VERSION = "1"`；描述符接受 `PluginDescriptor` / dict / module
（含 `PLUGIN` 或 `PROTOCOL`+`NODE_TYPE`）/ class / str 五种形态）：

```toml
[project.entry-points."decodehub.protocols"]
myproto = "myhub_myproto"
```

外部包同样必须完成绑定/呈现/节点注册并通过加载期校验；本仓内置协议的目录
扫描与 entry point 发现可以共存，协议名重复即在启动期报错。

## 附A. 常见坑

| 症状 | 根因 |
|---|---|
| `绑定引用未注册节点类型` | binding 先于 decode 被导入（按 §2.8 模板顺序） |
| `协议目录 'x' 缺少合法 PLUGIN 描述符` | 新子包没写 `PLUGIN`，或辅助目录没用 `_` 前缀 |
| 表格里 kind 显示为原文 | `kind` 前缀 ≠ `present.protocol`（族匹配失败，静默 fallback） |
| 注册期报 `CSV 列名 'x' … 撞名` | 列名与先注册协议撞车：换全并集独特名（协议前缀惯例）；同语义共用列在 `shared_csv_columns` 显式声明 |
| 工具目录参数文案缺失 | `PARAMS` 某项没写 `doc` |
| 图构建拒绝数字源 | binding 声明了 `analog_direct`（此类协议只收模拟源） |
| 解码中断/抛异常处理了信号缺陷 | 数据缺陷必须是事件字段（ADR-004），`raise` 只留给配置错误 |
