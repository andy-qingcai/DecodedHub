"""SMBus 协议绑定（ADR-014/ADR-027）：分层链纯事件消费者，上游 i2c。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="smbus",
    node_type="smbus_decode",
    roles=(),
    hint="SMBus 2.0 over I2C 分层链（ADR-027）：消费 i2c.transfer 事件识别 "
         "Send/Receive Byte、Write/Read Byte、Word（低字节在前）、Process Call、"
         "Block（N≤32）操作，CRC-8 PEC 校验（auto/on/off）；"
         "纯事件消费者，锁定本协议前须先在同源锁定 i2c",
    upstream="i2c",
))
