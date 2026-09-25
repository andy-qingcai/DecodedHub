"""USB 1.1 协议模块——自描述插件（ADR-026：本目录即全部，新增协议零外部改动）。

decode.py 解码节点 / encode.py 合成编码 / binding.py 协议绑定（ADR-014）/
present.py 呈现约定（ADR-013）/ payload.py 载荷提取（ADR-016）/
events.py 事件类型 / bitops.py 位级辅助（CRC/NRZI/线状态）/ README.md 原理。
导入本包即完成全部注册，PLUGIN 描述符供 plugins 的目录扫描发现。
"""

from ...plugins import PluginDescriptor

from .decode import Usb11DecodeNode  # noqa: F401  @register 解码节点（须先于 binding）
from . import binding as _binding    # noqa: F401  注册 ProtocolBinding（ADR-014）
from . import present as _present    # noqa: F401  注册 Presentation（ADR-013）
from . import payload as _payload    # noqa: F401  注册载荷提取器（ADR-016）
from . import encode as _encode      # noqa: F401  合成编码（测试/样例造数据）
from .events import Usb11Event       # noqa: F401  协议事件（顶层经 __getattr__ 兼容可达）

PLUGIN = PluginDescriptor(protocol="usb11", module=__name__, node_type="usb11_decode")
