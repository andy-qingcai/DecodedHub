"""A429 协议绑定（ADR-014）：角色/需求/通道别名/一句话提示。"""

from __future__ import annotations

from ...bindings import ProtocolBinding, register_binding

register_binding(ProtocolBinding(
    protocol="a429",
    node_type="a429_decode",
    roles=("apos", "aneg"),
    needs={"min_digital": 2},
    role_aliases={
        "apos": frozenset({"apos", "a_pos", "a429_a", "a429_p", "a429+", "a",
                           "tx_a", "txa", "a429_apos"}),
        "aneg": frozenset({"aneg", "a_neg", "a429_b", "a429_n", "a429-", "b",
                           "tx_b", "txb", "a429_aneg"}),
    },
    hint="ARINC 429 航空总线（差分双极性 RZ 三态，32 位定长字，无同步字）："
         "a_pos/a_neg 双线还原三态位流，脉冲自时钟采样，字边界靠 ≥min_gap_bits "
         "位时间的静默间隔定界；label 八进制、奇校验；100k/12.5k 速率 auto 仲裁",
))
