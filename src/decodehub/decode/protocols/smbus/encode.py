"""SMBus 合成编码器：SMBus 事务 → i2c 事务结构（往返测试的编码方向）。

产出可直接喂给 ``protocols.i2c.encode.encode_i2c`` 的事务结构列表（该函数再
合成 SCL/SDA 波形）——分层链的测试即沿
``encode_smbus → encode_i2c → i2c 解码 → smbus 解码`` 全链路往返。
PEC 在编码端按 SMBus 2.0 §8 计算（CRC-8 poly 0x07，pec.py 与解码端共实现，
覆盖从地址字节起）：写操作 PEC 为写 phase 末字节；读/组合操作 PEC 为读
phase 末字节（地址字节本身由 encode_i2c 按 addr+read 自行生成，不在 data 里）。
"""

from __future__ import annotations

from .pec import ALL_OPS, SMBUS_BLOCK_MAX, crc8_smbus, pec_coverage


def encode_smbus(transactions: list[dict], *, pec: bool = True) -> list[dict]:
    """SMBus 事务列表 → i2c 事务结构列表（喂 ``protocols.i2c.encode.encode_i2c``）。

    transactions 每项：
      {"op": <ALL_OPS 之一>, "addr": 7-bit int,
       "command": int（receive_byte 必须缺省）,
       "data": [int...]  —— 数据载荷，线上序（word 低字节在前；
                            process_call = [写lo, 写hi, 读lo, 读hi]；
                            block = count 之后的 N 字节，count 由长度推导）,
       "final_nack": bool（可选，读 phase 末字节主机 NACK——真实 SMBus 读
                            惯例；缺省 False 保持波形零错误）}

    组合操作（read_byte/read_word/block_read/process_call）产生两个 i2c 事务，
    前者带 repeat_next=True（重复 START 连接写 phase 与读 phase，i2c 解码端
    合并为同一 transfer）。
    配置错误（未知 op、command/载荷长度不符、block 超限）→ ValueError，fail fast。
    """
    out: list[dict] = []
    for t in transactions:
        op = t["op"]
        if op not in ALL_OPS:
            raise ValueError(f"未知 SMBus 操作: {op!r}（支持: {ALL_OPS}）")
        addr = int(t["addr"]) & 0x7F
        command = t.get("command")
        data = [int(b) & 0xFF for b in t.get("data", [])]
        final_nack = bool(t.get("final_nack"))

        def emit(read: bool, payload: list[int], *, repeat_next: bool = False,
                 nack: bool = False) -> None:
            txn = {"addr": addr, "read": read, "data": list(payload)}
            if repeat_next:
                txn["repeat_next"] = True
            if nack:
                txn["final_nack"] = True
            out.append(txn)

        if op == "send_byte":
            _expect(command is not None, op, "command 必填")
            _expect(data == [], op, "send_byte 无数据载荷")
            emit(False, [command] + _pec(addr, op, command, [], pec))
        elif op == "write_byte":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) == 1, op, "载荷须恰 1 字节")
            emit(False, [command, *data] + _pec(addr, op, command, data, pec))
        elif op == "write_word":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) == 2, op, "载荷须恰 2 字节（低字节在前）")
            emit(False, [command, *data] + _pec(addr, op, command, data, pec))
        elif op == "block_write":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) >= 2, op,
                    "count=1 的 block 与 write_word（低字节=0x01）线上字节全同"
                    "（含 PEC 覆盖），被动解码原理性不可区分——合成端不支持")
            _expect(len(data) <= SMBUS_BLOCK_MAX, op,
                    f"block 载荷须 ≤{SMBUS_BLOCK_MAX} 字节，实际 {len(data)}")
            emit(False, [command, len(data), *data]
                 + _pec(addr, op, command, data, pec))
        elif op == "receive_byte":
            _expect(command is None, op, "receive_byte 无 command")
            _expect(len(data) == 1, op, "载荷须恰 1 字节")
            emit(True, data + _pec(addr, op, None, data, pec), nack=final_nack)
        elif op == "read_byte":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) == 1, op, "载荷须恰 1 字节")
            emit(False, [command], repeat_next=True)
            emit(True, data + _pec(addr, op, command, data, pec), nack=final_nack)
        elif op == "read_word":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) == 2, op, "载荷须恰 2 字节（低字节在前）")
            emit(False, [command], repeat_next=True)
            emit(True, data + _pec(addr, op, command, data, pec), nack=final_nack)
        elif op == "block_read":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) >= 2, op,
                    "count=1 的 block 与 read_word（低字节=0x01）线上字节全同"
                    "（含 PEC 覆盖），被动解码原理性不可区分——合成端不支持")
            _expect(len(data) <= SMBUS_BLOCK_MAX, op,
                    f"block 载荷须 ≤{SMBUS_BLOCK_MAX} 字节，实际 {len(data)}")
            emit(False, [command], repeat_next=True)
            emit(True, [len(data), *data] + _pec(addr, op, command, data, pec),
                 nack=final_nack)
        elif op == "process_call":
            _expect(command is not None, op, "command 必填")
            _expect(len(data) == 4, op, "载荷须恰 4 字节 [写lo, 写hi, 读lo, 读hi]")
            emit(False, [command, *data[:2]], repeat_next=True)
            # process_call 的 PEC 覆盖跨写/读两 phase（pec_coverage 处理），
            # PEC 字节按规范落在读 phase 末尾
            emit(True, data[2:] + _pec(addr, op, command, data, pec),
                 nack=final_nack)
        else:  # pragma: no cover —— 词表自检保证不可达
            raise ValueError(f"未知 SMBus 操作: {op!r}")
    return out


def _pec(addr: int, op: str, command: int | None, data: list[int],
         pec: bool) -> list[int]:
    """[PEC 字节]（pec=True 时按规范覆盖计算；pec=False 时空）。"""
    if not pec:
        return []
    return [crc8_smbus(pec_coverage(addr, op, command, data))]


def _expect(cond: bool, op: str, msg: str) -> None:
    if not cond:
        raise ValueError(f"SMBus {op}: {msg}（配置错误，fail fast）")
