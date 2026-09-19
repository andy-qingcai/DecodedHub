"""JTAG 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="jtag",
    node_type="jtag_decode",
    roles=("clk", "tms", "tdi"),
    optional_roles=("tdo",),
    needs={"min_digital": 3},
    role_aliases={
        "clk": frozenset({"tck", "clk", "clock", "sck"}),
        "tms": frozenset({"tms"}),
        "tdi": frozenset({"tdi"}),
        "tdo": frozenset({"tdo"}),
    },
    hint="IEEE 1149.1 JTAG：TAP 16 状态机跟踪 + IR/DR 移位扫描（TDI/TDO 位流，"
         "Pause 暂停合并为一次扫描）；缺省第 1/2/3 数字通道作 TCK/TMS/TDI，TDO 可选",
))
