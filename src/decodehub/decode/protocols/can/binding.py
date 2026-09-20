"""CAN 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="can",
    node_type="can_decode",
    roles=("rx",),
    needs={"min_digital": 1},
    role_aliases={
        "rx": frozenset({"rx", "can", "can_h", "canh", "can_l", "canl",
                         "can_rx", "can_bit", "bit"}),
    },
    hint="CAN 2.0A/2.0B + CAN FD 单线位流（CAN_H/CAN_L/CAN_RX 任一探头）：隐→显沿"
         "硬同步逐位采样，标准/扩展 ID、远程帧、位填充去填充、CRC-15；FD 含 BRS"
         "双速率、SBC、CRC-17/21",
))
