"""LIN 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="lin",
    node_type="lin_decode",
    roles=("lin",),
    needs={"min_digital": 1},
    role_aliases={
        "lin": frozenset({"lin", "lin_bus", "lin_rx", "bus", "rx", "data"}),
    },
    hint="LIN 2.x/1.x 汽车单线（UART 8N1 位流）：break+0x55 同步+PID 奇偶+"
         "1–8 字节数据+256 反码和校验（classic/enhanced/auto，诊断帧 0x3C–0x3F "
         "恒 classic）；lin 角色缺省取第一个数字通道",
))
