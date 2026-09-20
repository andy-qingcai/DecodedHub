"""SWD 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="swd",
    node_type="swd_decode",
    roles=("clk", "dio"),
    needs={"min_digital": 2},
    role_aliases={
        "clk": frozenset({"clk", "swclk", "clock", "sck"}),
        "dio": frozenset({"dio", "swdio", "data"}),
    },
    hint="ARM SWD 两线调试口：8 位请求 + turnaround + 3 位 ACK + 33 位数据；"
         "缺省第 1/2 数字通道作 SWCLK/SWDIO",
))
