"""MDIO 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="mdio",
    node_type="mdio_decode",
    roles=("mdc", "mdio"),
    needs={"min_digital": 2},
    role_aliases={
        "mdc": frozenset({"mdc", "clk", "clock", "sck"}),
        "mdio": frozenset({"mdio", "dio", "data", "sda"}),
    },
    hint="IEEE 802.3 CL22/CL45 以太网 PHY 管理口（MDC+MDIO）：preamble+ST+OP+"
         "地址+TA+16 位数据，MDC 上升沿采样；缺省第 1/2 数字通道作 MDC/MDIO",
))
