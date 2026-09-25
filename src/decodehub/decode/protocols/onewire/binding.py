"""1-Wire 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="onewire",
    node_type="onewire_decode",
    roles=("dq",),
    needs={"min_digital": 1},
    role_aliases={
        "dq": frozenset({"dq", "onewire", "1-wire", "ow", "data"}),
    },
    hint="Maxim/ADI 1-Wire 单线总线：复位/presence + LSB 先行时隙位流；"
         "Match/Read/Search ROM 后恢复 64 位 ROM ID（CRC-8 Dallas 校验）；"
         "dq 角色缺省取第一个数字通道",
))
