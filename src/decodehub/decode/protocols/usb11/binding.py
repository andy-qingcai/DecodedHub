"""USB 1.1 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="usb11",
    node_type="usb11_decode",
    roles=("dp", "dm"),
    needs={"min_digital": 2},
    role_aliases={
        "dp": frozenset({"dp", "dplus", "d_plus", "usb_dp", "dp+", "d+"}),
        "dm": frozenset({"dm", "dminus", "d_minus", "usb_dm", "dm-", "d-"}),
    },
    hint="USB 1.1 低速/全速差分对（D+/D−）被动包级解码：SYNC/PID 反码校验、"
         "token/SOF/data/handshake、NRZI 去填充、CRC5/CRC16、EOP 完整性；"
         "错误事件化不中断，恢复点 = 下一个 SYNC",
))
