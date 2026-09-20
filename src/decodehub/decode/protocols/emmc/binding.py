"""eMMC 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。

CLK + CMD 必需；DAT0..7 可选（缺省只解码命令/响应相；映射 DAT0 即进入
数据相，宽度 = 从 DAT0 起连续映射的线数）。
"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

_DAT_ALIASES = {f"dat{k}": frozenset({f"dat{k}", f"d{k}", f"data{k}"})
                for k in range(8)}

register_binding(ProtocolBinding(
    protocol="emmc",
    node_type="emmc_decode",
    roles=("clk", "cmd", "dat0", "dat1", "dat2", "dat3",
           "dat4", "dat5", "dat6", "dat7"),
    optional_roles=("dat0", "dat1", "dat2", "dat3",
                    "dat4", "dat5", "dat6", "dat7"),
    needs={"min_digital": 2},
    role_aliases={
        "clk": frozenset({"clk", "clock", "sck", "mmcclk"}),
        "cmd": frozenset({"cmd", "command", "mmccmd"}),
        **_DAT_ALIASES,
    },
    hint="eMMC 嵌入式存储总线（CLK+CMD 必需，DAT0..7 可选）：48 位命令/响应"
         "帧 + R2 长响应 + 1/4/8 位数据块（每线 CRC16）；缺省第 1/2 数字通道"
         "作 CLK/CMD",
))
