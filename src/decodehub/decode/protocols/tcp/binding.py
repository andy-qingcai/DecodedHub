"""TCP 协议绑定（ADR-014）：分层链纯事件消费者（ADR-027）。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="tcp",
    node_type="tcp_decode",
    roles=(),
    upstream="ipv4",
    hint="TCP 分层解码链（上游 ipv4）：仅消费 protocol=6 的 ipv4.packet payload，"
         "解析端口/seq/ack/标志集/窗口 + 伪头校验和，事件 tcp.segment 与"
         " tcp.flow 流汇总；锁前须先在同源上锁 ipv4",
    tool_params_doc={"ipv4_source": "上游 ipv4 锁（完整键 `源|实例名` 或 实例名；"
                                    "同源唯一 ipv4 锁时可省）"},
))
