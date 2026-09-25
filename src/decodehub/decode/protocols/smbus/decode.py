"""SMBus 解码器（分层链，ADR-027：消费 i2c.transfer 事件，纯事件消费者）。

输入 = 上游 i2c 解码节点的 ``i2c.transfer`` 汇总事件（address/read/data_bytes/
acks 字节级摘要）；输出 = ``smbus.transaction`` 事务事件。节点不接触波形——
建图由 binding.upstream="i2c" 驱动（上游锁整图克隆，其汇直连本节点）。

按字节语法把传输归类为 SMBus 2.0 常用操作（README 成表）。字节语法存在固有
歧义（组合事务合并后 phase 边界不在事件里，README 假设 A1）：读方向 n==3/5
既可能是固定形状（Read Word / Process Call）也可能是 block read（count=1/3）。
本解码器把**固定形状排为高优先候选**，并在 pec=on/auto 下用 PEC 覆盖校验
充当形状判别器——CRC 通过的候选胜出，count=1/3 的 block read 在带 PEC 总线
上可被唯一还原（pec=off 时退回固定形状优先约定）。PEC 按 pec 参数以 CRC-8
（poly 0x07，pec.py 与编码端共实现）校验。解码错误一律是事件 errors 字段
（ADR-004），单笔缺陷不中断后续事务。
"""

from __future__ import annotations

from typing import Any

from ...schema import register_error_codes
from ...graph import Param
from ...registry import register
from .events import SmbusEvent
from .pec import ALL_OPS, SMBUS_BLOCK_MAX, crc8_smbus, pec_coverage

# 本协议新增错误码（nack/truncated/no-address 等沿用核心词表，schema.py）
register_error_codes({"pec", "block_len", "unsupported"})


@register
class SmbusDecodeNode:
    TYPE = "smbus_decode"
    INPUTS = {"in": "events"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "pec": Param("enum", default="auto", choices=("auto", "on", "off"),
                     doc="PEC 处理：auto=逐事务探测（末字节 CRC-8 通过视为 PEC 并作"
                         "形状判别；否则按无 PEC 归类，两种解读均不可归类才报 pec）；"
                         "on=强制按带 PEC 解读（不符即报 pec）；off=不解析 PEC"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        events: list[Any] = inputs["in"]
        pec_mode = params["pec"]
        out: list[SmbusEvent] = []
        for ev in events:
            # 分路语义（ADR-027）：只消费上游 i2c 的 transfer 汇总，其余丢弃
            if ev.kind.split(".")[0] != "i2c" or ev.kind != "i2c.transfer":
                continue
            out.append(self._decode_transfer(ev, pec_mode))
        return {"out": out}

    # ------------------------------------------------------------------

    def _decode_transfer(self, tr, pec_mode: str) -> SmbusEvent:
        d = list(getattr(tr, "data_bytes", None) or [])
        addr = getattr(tr, "address", None)
        read = getattr(tr, "read", None)
        ev = SmbusEvent("smbus.transaction", tr.t_start, tr.t_end, "",
                        errors=list(tr.errors),  # nack/truncated/no-address 透传
                        ann_class="data", addr=addr)

        def finish(op=None, command=None, data=None, pec_ok=None,
                   errors=None) -> SmbusEvent:
            ev.op = op
            ev.command = command
            ev.data = list(data or [])
            ev.pec_ok = pec_ok
            if errors:
                ev.errors.extend(errors)
            ev.label = _label(ev)
            if ev.errors:
                ev.ann_class = "err"
            return ev

        if "truncated" in ev.errors or "no-address" in ev.errors:
            # 传输不完整/无地址：语义不可判定，字节照实呈现（README 假设 A5）
            return finish(command=d[0] if d else None, data=d[1:])
        if getattr(tr, "is_10bit", False):
            ev.errors.append("unsupported")  # SMBus 2.0 仅 7-bit 地址
            return finish(command=d[0] if d else None, data=d[1:])
        if read is None:
            ev.errors.append("unsupported")
            return finish(command=d[0] if d else None, data=d[1:])

        return finish(**_resolve(addr, read, d, pec_mode))


# ------------------------------------------------------------ 字节语法归类 ---

def _candidates(addr: int, read: bool, d: list[int]) -> list[dict]:
    """按字节语法给出一次传输的全部可行归类（优先级序，README 假设 A1）。

    固定形状（send/write/read byte、word、process_call、receive_byte）优先，
    block 语法作低优先候选（PEC 校验可从候选中判别，见 _resolve）。
    每个候选是 finish() 关键字参数；无候选可行时返回 [unsupported]。
    """
    n = len(d)
    out: list[dict] = []
    if read:
        # 组合事务（写 phase + Sr 读 phase 合并，方向取最后一次 START）或纯读
        if n == 1:
            out.append(dict(op="receive_byte", command=None, data=d[0:1]))
        if n == 2:
            out.append(dict(op="read_byte", command=d[0], data=d[1:2]))
        if n == 3:
            out.append(dict(op="read_word", command=d[0], data=d[1:3]))
        if n == 5:
            out.append(dict(op="process_call", command=d[0], data=d[1:5]))
        if n >= 3 and d[1] == n - 2:
            # 低优先候选（n==3/5 与固定形状共存的 count=1/3 由 PEC 判别）
            if d[1] <= SMBUS_BLOCK_MAX:
                out.append(dict(op="block_read", command=d[0], data=d[2:]))
            else:
                out.append(dict(op=None, command=d[0], data=d[1:],
                                errors=["block_len"]))
    else:
        if n == 1:
            out.append(dict(op="send_byte", command=d[0], data=[]))
        if n == 2:
            out.append(dict(op="write_byte", command=d[0], data=d[1:2]))
        if n == 3:
            out.append(dict(op="write_word", command=d[0], data=d[1:3]))
        if n >= 3 and d[1] == n - 2:
            # 低优先候选（n==3 与 write_word 共存的 count=1 由 PEC 判别）
            if d[1] <= SMBUS_BLOCK_MAX:
                out.append(dict(op="block_write", command=d[0], data=d[2:]))
            else:
                out.append(dict(op=None, command=d[0], data=d[1:],
                                errors=["block_len"]))
    if not out:
        out.append(dict(op=None, command=d[0] if n else None, data=d[1:],
                        errors=["unsupported"]))
    return out


def _pec_ok(addr: int, cls: dict, candidate: int) -> bool:
    """candidate 是否为该归类下的合法 PEC（cls.data 为剥离 PEC 后的载荷）。"""
    if cls["op"] is None or "unsupported" in cls.get("errors", ()):
        return False
    want = pec_coverage(addr, cls["op"], cls["command"], cls["data"])
    return crc8_smbus(want) == candidate


def _resolve(addr: int, read: bool, d: list[int], pec_mode: str) -> dict:
    """pec 参数的三种解读策略 → finish() 关键字参数（README「解码器」§4）。"""
    if pec_mode == "off" or len(d) < 2:
        # off / 无 PEC 容身之地：按无 PEC 归类，取最高优先候选
        return {**_candidates(addr, read, d)[0], "pec_ok": None}

    stripped = _candidates(addr, read, d[:-1])  # 「末字节 = PEC」假设下的归类
    for cls in stripped:
        if _pec_ok(addr, cls, d[-1]):
            return {**cls, "pec_ok": True}  # PEC 校验通过 = 该形状可信

    if pec_mode == "on":
        cls = stripped[0]
        cls["errors"] = list(cls.get("errors", [])) + ["pec"]
        return {**cls, "pec_ok": False}

    # auto：带 PEC 解读全部落空 → 退回无 PEC 归类（无 PEC 业务流量零误报，
    # 除 CRC 碰撞 1/256，README A6）；两种解读均不可归类 → 报 pec（A7）
    first = _candidates(addr, read, d)[0]
    if first["op"] is None and "unsupported" in first.get("errors", ()):
        first = {**first, "errors": list(first["errors"]) + ["pec"],
                 "pec_ok": False}
        return first
    return {**first, "pec_ok": None}


def _label(ev: SmbusEvent) -> str:
    op = ev.op or "?"
    a = f"@0x{ev.addr:02X}" if ev.addr is not None else "@?"
    c = f" cmd=0x{ev.command:02X}" if ev.command is not None else ""
    body = " ".join(f"{b:02X}" for b in ev.data[:16])
    if len(ev.data) > 16:
        body += f" …+{len(ev.data) - 16}B"
    p = " PEC" if ev.pec_ok else ""
    return f"{op} {a}{c} [{body}]{p}"


# 词表自检：ALL_OPS 与归类/覆盖实现一致（typo 即启动期暴露）
assert set(ALL_OPS) == {
    "send_byte", "receive_byte", "write_byte", "read_byte",
    "write_word", "read_word", "process_call", "block_write", "block_read",
}
