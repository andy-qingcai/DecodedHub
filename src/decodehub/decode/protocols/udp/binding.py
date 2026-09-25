"""UDP 协议绑定（ADR-014）：分层链纯事件消费者（ADR-027）。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="udp",
    node_type="udp_decode",
    roles=(),
    upstream="ipv4",
    hint="UDP 分层解码链（上游 ipv4）：仅消费 protocol=17 的 ipv4.packet payload，"
         "解析端口/长度/校验和（0x0000=未计算不校验），事件 udp.datagram 携带"
         " payload；锁前须先在同源上锁 ipv4",
    tool_params_doc={"ipv4_source": "上游 ipv4 锁（完整键 `源|实例名` 或 实例名；"
                                    "同源唯一 ipv4 锁时可省）"},
))
