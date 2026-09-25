"""Ethernet 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="ethernet",
    node_type="ethernet_decode",
    roles=("tdp", "tdm"),
    role_aliases={
        "tdp": frozenset({"tdp", "td+", "td_p", "tx+", "txp", "td", "p"}),
        "tdm": frozenset({"tdm", "td-", "td_m", "tx-", "txn", "txm", "td", "n"}),
    },
    needs={"min_digital": 2},
    hint="Ethernet 10BASE-T 差分对（TD+/TD−）被动解码：Manchester 双相码 MAC 帧，"
         "差分包络定界 + SFD 同步、EtherType/LLC、单 VLAN tag、CRC-32 FCS；"
         "100BASE-TX 及更高速率不支持",
))
