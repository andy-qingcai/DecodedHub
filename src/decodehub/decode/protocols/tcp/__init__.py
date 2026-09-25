"""TCP 协议模块——自描述插件（ADR-026：本目录即全部，新增协议零外部改动）。

分层链节点（ADR-027）：decode.py 消费上游 ipv4.packet（protocol=6）的 payload
字节 / encode.py 合成段字节串 / binding.py upstream 声明 / present.py 呈现约定 /
payload.py 载荷提取 / events.py 事件类型 / README.md 原理。
导入本包即完成全部注册，PLUGIN 描述符供 plugins 的目录扫描发现。
"""

from ...plugins import PluginDescriptor

from .decode import TcpDecodeNode    # noqa: F401  @register 解码节点（须先于 binding）
from . import binding as _binding    # noqa: F401  注册 ProtocolBinding（ADR-014）
from . import present as _present    # noqa: F401  注册 Presentation（ADR-013）
from . import payload as _payload    # noqa: F401  注册载荷提取器（ADR-016）
from . import encode as _encode      # noqa: F401  合成编码（测试/样例造数据）
from .events import TcpEvent, TcpFlowEvent  # noqa: F401  协议事件（__getattr__ 可达）

PLUGIN = PluginDescriptor(protocol="tcp", module=__name__, node_type="tcp_decode")
