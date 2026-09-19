"""SDIO 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="sdio",
    node_type="sdio_decode",
    roles=("clk", "cmd"),
    needs={"min_digital": 2},
    role_aliases={
        "clk": frozenset({"clk", "sdclk", "clock", "sck", "scl"}),
        "cmd": frozenset({"cmd", "sdcmd", "sdio", "command", "dio", "data"}),
    },
    hint="SD/SDIO 总线命令线：48 位命令/响应（R1/R3–R7）+ 136 位 R2（CID/CSD），"
         "CRC7 校验、按前导命令分类响应；缺省第 1/2 数字通道作 SDCLK/SDCMD",
))
