"""WS2812 协议绑定（ADR-014）：角色/需求/图路径声明。

数字源走普通数字路径；模拟探头采集经 slicer 切片后同样进节点（sliced 图形，
核心 `build_lock_graph` 按源类型自动分派）。
"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="ws2812",
    node_type="ws2812_decode",
    roles=("din",),
    needs={"min_digital": 1},
    hint="WS2812/SK6812 单线 LED 链（NRZ 高脉宽判 0/1，GRB/RGB、24/32 位像素，"
         "复位锁存分帧）；din 角色缺省取第一个数字通道，模拟源经 slicer 切片",
))
