"""合成协议支持（ADR-026 派生化清单测试的自证用）——非 conftest 的普通助手模块。

真实协议经目录扫描在 import 期走同一注册路径；合成协议在测试内直接调用
同一批注册 API，teardown 全量回滚，不污染其他测试的全局断言。
（不放 tests/unit/conftest.py：该文件名会遮蔽 tests/conftest.py 的
``from conftest import …`` 旧式导入。）
"""

from __future__ import annotations

import pytest

# 字典序排在全部真实协议之后；fields 呈现恒在尾（特殊排序键）不受影响
SYNTH_PROTOCOL = "zzsynth"


class SyntheticProtocol:
    """测试内临时注册一个完整契约的假协议：节点 + 绑定 + 呈现。

    用途：自证「登记清单测试全部派生化后，新增协议零测试文件改动」——
    注册完成后，各注册表/能力矩阵/CSV 并集/预览并集自动一致接纳它。
    """

    def __init__(self) -> None:
        self.protocol = SYNTH_PROTOCOL
        self.node_type = f"{SYNTH_PROTOCOL}_decode"
        self.kind = f"{SYNTH_PROTOCOL}.item"
        self.csv_column = f"{SYNTH_PROTOCOL}_value"  # 全并集独特（撞名会注册期报错）

    def register(self) -> None:
        from decodehub.decode import schema
        from decodehub.decode.bindings import ProtocolBinding, register_binding
        from decodehub.decode.graph import Param
        from decodehub.decode.presentation import (Presentation,
                                                   register_presentation)
        from decodehub.decode.registry import register

        def run(_self, inputs, params):
            return {"out": list(inputs["in"])}

        register(type(self.node_type, (), {
            "TYPE": self.node_type,
            "INPUTS": {"in": "events"},
            "OUTPUTS": {"out": "events"},
            "PARAMS": {"prefix": Param("str", default="", doc="标签前缀")},
            "run": run,
        }))
        register_binding(ProtocolBinding(
            protocol=self.protocol, node_type=self.node_type, roles=(),
            hint="合成协议（测试用，纯事件消费者）",
        ))
        register_presentation(Presentation(
            protocol=self.protocol,
            kind_cn={self.kind: "合成·项"},
            event_fields=("value",),
            csv_columns=((self.csv_column, lambda ev: ev.label),),
            preview_kinds=(self.kind,),
        ))
        assert schema._KNOWN_KINDS  # 注册成功自检（失败立即暴露而非静默）

    def cleanup(self) -> None:
        from decodehub.decode import schema
        from decodehub.decode.bindings import _BINDINGS
        from decodehub.decode.plugins import _loaded
        from decodehub.decode.presentation import _PRESENTATIONS
        from decodehub.decode.registry import NODE_REGISTRY

        _BINDINGS.pop(self.protocol, None)
        _PRESENTATIONS.pop(self.protocol, None)
        NODE_REGISTRY.pop(self.node_type, None)
        schema._KNOWN_KINDS.discard(self.kind)
        schema._KNOWN_FIELDS.pop(self.protocol, None)
        _loaded.pop(self.protocol, None)  # load_plugins(extra) 会缓存描述符


@pytest.fixture()
def synthetic_protocol():
    """注册一个完整契约的合成协议，测试结束后彻底回滚。"""
    synth = SyntheticProtocol()
    synth.register()
    yield synth
    synth.cleanup()
