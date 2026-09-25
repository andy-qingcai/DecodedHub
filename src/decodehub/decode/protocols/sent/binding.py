"""SENT 协议绑定（ADR-014）：角色/需求/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="sent",
    node_type="sent_decode",
    roles=("sent",),
    needs={"min_digital": 1},
    role_aliases={
        "sent": frozenset({"sent", "sent_sig", "sent_tx", "sent_out", "sent_signal"}),
    },
    hint="SAE J2716 SENT 单线边沿间隔编码（下拉开漏、空闲高）：nibble=相邻下降沿"
         "间隔（sync 56 tick、数据 12+值 tick），帧=sync+status+6 数据 nibble+"
         "CRC-4+可选 pause；sent 角色缺省取第一个数字通道",
))
