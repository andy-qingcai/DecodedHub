"""WS2812 协议模块——自描述插件（ADR-026：本目录即全部，新增协议零外部改动）。

decode.py 解码节点 / encode.py 合成编码 / binding.py 协议绑定（ADR-014）/
present.py 呈现约定（ADR-013）/ events.py 事件类型 / README.md 原理。
导入本包即完成全部注册，PLUGIN 描述符供 plugins 的目录扫描发现。

无 payload.py：像素颜色不是自然字节流，`value`（线位原始拼值）已随事件发布
（i2s/avsbus 先例），字段规格引擎可直接消费。
"""

from ...plugins import PluginDescriptor

from .decode import Ws2812DecodeNode  # noqa: F401  @register 解码节点（须先于 binding）
from . import binding as _binding   # noqa: F401  注册 ProtocolBinding（ADR-014）
from . import present as _present   # noqa: F401  注册 Presentation（ADR-013）
from . import encode as _encode     # noqa: F401  合成编码（测试/样例造数据）
from .events import Ws2812Event     # noqa: F401  协议事件（顶层经 __getattr__ 兼容可达）

PLUGIN = PluginDescriptor(protocol="ws2812", module=__name__, node_type="ws2812_decode")
