"""A429 协议模块——自描述插件（ADR-026：本目录即全部，新增协议零外部改动）。

decode.py 解码节点 / encode.py 合成编码 / binding.py 协议绑定（ADR-014）/
present.py 呈现约定（ADR-013）/ events.py 事件类型 / README.md 原理。
导入本包即完成全部注册，PLUGIN 描述符供 plugins 的目录扫描发现。

无 payload.py：ARINC 429 字段按字语义呈现（label/SDI/SSM/19 位 data），
无自然字节流载荷可提取（i3c/avsbus 先例）。
"""

from ...plugins import PluginDescriptor

from .decode import A429DecodeNode  # noqa: F401  @register 解码节点（须先于 binding）
from . import binding as _binding   # noqa: F401  注册 ProtocolBinding（ADR-014）
from . import present as _present   # noqa: F401  注册 Presentation（ADR-013）
from . import encode as _encode     # noqa: F401  合成编码（测试/样例造数据）
from .events import A429Event       # noqa: F401  协议事件（顶层经 __getattr__ 兼容可达）

PLUGIN = PluginDescriptor(protocol="a429", module=__name__, node_type="a429_decode")
