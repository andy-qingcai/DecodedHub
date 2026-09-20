"""I2S 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="i2s",
    node_type="i2s_decode",
    roles=("sck", "ws", "sd"),
    role_aliases={
        "sck": frozenset({"sck", "bclk", "clk", "bit_clk"}),
        "ws": frozenset({"ws", "lrclk", "fs", "word_select"}),
        "sd": frozenset({"sd", "sdata", "data", "sdin", "sdout"}),
    },
    needs={"min_digital": 3},
    hint="三线音频同步总线（Philips I2S / 左对齐 / 右对齐）：SCK 上升沿采样、"
         "WS 划分左右声道槽、MSB 先行；缺省第 1/2/3 数字通道作 SCK/WS/SD",
))
