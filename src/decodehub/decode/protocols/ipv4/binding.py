"""IPv4 协议绑定（ADR-014）：分层链纯事件消费者（ADR-027）。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="ipv4",
    node_type="ipv4_decode",
    roles=(),
    upstream="ethernet",
    hint="IPv4 分层解码链（上游 ethernet）：消费同源 ethernet.frame"
         "（EtherType 0x0800）的 payload 字节，解析 IP 头 + 校验和 + 分片标记，"
         "事件 ipv4.packet 携带传输层 payload；锁前须先在同源上锁 ethernet",
    tool_params_doc={"ethernet_source": "上游 ethernet 锁（完整键 `源|实例名` 或"
                                        " 实例名；同源唯一 ethernet 锁时可省）"},
))
