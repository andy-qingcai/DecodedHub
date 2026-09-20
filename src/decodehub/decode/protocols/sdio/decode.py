"""SD/SDIO 总线命令线（CMD）被动解码器。

协议事实（SD Part 1 Physical Layer Simplified Spec v9.10 §4.5/§4.7/§4.9；
SDIO Part E1 Simplified Spec v3.00 §3.3/§5）：
- 两线：SDCLK（host 驱动时钟）、SDCMD（双向命令线，空闲被拉高）——本解码器
  只吃命令线；DAT0-3 上的数据块（CRC16）不在范围内（README 已知边界）；
- 发送方在时钟下降沿驱动 CMD，接收方在上升沿采样（``sample_edge`` 可反选）；
- 命令（host→card，48 位，MSB 先行）：start=0, tx=1, index[45:40],
  arg[39:8], CRC7[7:1]（G=x^7+x^3+1，保护 40 位）, end=1；
- 响应（card→host）：R1/R1b/R5/R6/R7 = 48 位（tx=0，索引回显请求）；
  R2（CID/CSD，应 CMD2/9/10）= 136 位，[133:128] 保留 111111、[127:1] 为寄存器
  内容含内部 CRC7（内部 CRC 保护 120 位）；R3/R4（应 ACMD41/CMD5）= 48 位且
  [45:40] 与 [7:1] 均为保留 111111——无 CRC 保护；
- 帧间 CMD 释放为高 ≥NCR（2..8 时钟）；同步 = 空闲高电平后的起始位 0。

应答类型按前导命令上下文分类（R3/R4 线上形态相同，只能靠上下文区分）：
CMD2/9/10→R2、CMD3→R6、CMD5→R4、CMD8→R7、CMD41(ACMD41)→R3、CMD52/53→R5、
其余→R1。无上下文（采集自响应中段开始）时按形态降级：索引 63 → r3、
否则 r1——已知边界，README 详述。

解码错误是事件字段（ADR-004）：crc / framing / truncated（核心词表已有，
无需 register_error_codes）。解码永不中断，恢复点 = 下一个"高电平后的 0"。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import SdioEvent
from ...graph import Param
from ...registry import register


def crc7(protected: int, nbits: int) -> int:
    """SD CRC-7（Part1 §4.5）：G(x)=x^7+x^3+1，MSB 先行，M(x)·x^7 除 G(x) 余数。

    ``protected`` 为被保护位串（MSB 先行整数），``nbits`` 为其位数（命令/响应
    40，R2 内部 120）。规范 §4.5 三条示例位串为测试锚（test_sd1）。
    """
    reg = 0
    for i in range(nbits - 1, -1, -1):
        top = ((reg >> 6) & 1) ^ ((protected >> i) & 1)
        reg = (reg << 1) & 0x7F
        if top:
            reg ^= 0x09
    return reg


# 前导命令索引 → 应答类型（R3/R4 线上形态相同，上下文是唯一区分手段）
_RESP_CTX = {2: "r2", 9: "r2", 10: "r2", 3: "r6", 5: "r4", 8: "r7",
             41: "r3", 52: "r5", 53: "r5"}

_CMD_NAMES = {0: "GO_IDLE_STATE", 2: "ALL_SEND_CID", 3: "SEND_RELATIVE_ADDR",
              5: "IO_SEND_OP_COND", 7: "SELECT/DESELECT_CARD", 8: "SEND_IF_COND",
              9: "SEND_CSD", 10: "SEND_CID", 12: "STOP_TRANSMISSION",
              16: "SET_BLOCKLEN", 41: "SD_SEND_OP_COND", 52: "IO_RW_DIRECT",
              53: "IO_RW_EXTENDED", 55: "APP_CMD"}


@register
class SdioDecodeNode:
    TYPE = "sdio_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "clk": Param("str", default="", doc="SDCLK 通道名（空 = 第 1 通道）"),
        "cmd": Param("str", default="", doc="SDCMD 通道名（空 = 第 2 通道）"),
        "sample_edge": Param("enum", default="rising", choices=("rising", "falling"),
                             doc="CMD 采样时钟沿（标准为上升沿）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        clk = params["clk"] or (names[0] if names else "")
        cmd = params["cmd"] or (names[1] if len(names) > 1 else "")
        for n in (clk, cmd):
            if n and n not in names:
                raise ValueError(f"通道 {n!r} 不存在；可用: {names}")
        if not clk or not cmd:
            raise ValueError("缺少 SDCMD 通道；SDIO 需要 SDCLK + SDCMD 两个数字通道")
        if cmd == clk:
            raise ValueError(f"SDCLK 与 SDCMD 不能是同一通道 {clk!r}")

        target = 1 if params["sample_edge"] == "rising" else 0
        clk_t, clk_lv = wave.edge_stream(clk)
        sample_times = clk_t[clk_lv == target]
        times = [float(t) for t in sample_times]
        bits = [wave.level_at(cmd, t) for t in times]
        n = len(bits)
        prev_init = (wave.initial >> wave.bit_index(cmd)) & 1   # 总线空闲为高

        events: list[SdioEvent] = []
        prev_cmd: int | None = None   # 前导 host 命令索引（应答分类上下文）
        expect_r2 = False
        episode = False               # 失锁滑窗中（framing 已报，静默重锁）
        i = 0

        def window(j: int, length: int) -> int | None:
            """bits[j:j+length] 组词（MSB 先行）；越界返回 None。"""
            if j + length > n:
                return None
            w = 0
            for b in bits[j:j + length]:
                w = (w << 1) | b
            return w

        while i < n:
            # 锚点 = 空闲高电平之后的起始位 0（每个 1→0 跳变都是候选帧首）
            anchored = bits[i] == 0 and (bits[i - 1] == 1 if i > 0 else prev_init == 1)
            if not anchored:
                i += 1
                continue
            # tx 位（候选窗第 2 位）定方向与帧长
            if i + 1 >= n:
                if not episode:
                    events.append(SdioEvent(
                        "sdio.warn", times[i], times[-1], "帧截断（1/48 位）",
                        errors=["truncated"], ann_class="warn"))
                break
            is_resp = bits[i + 1] == 0
            length = 136 if (is_resp and expect_r2) else 48
            word = window(i, length)
            if word is None:          # 采集尾残窗 → truncated（ADR-004）
                if not episode:
                    what = "响应" if is_resp else "命令"
                    events.append(SdioEvent(
                        "sdio.warn", times[i], times[-1],
                        f"{what}截断（{n - i}/{length} 位）",
                        errors=["truncated"], ann_class="warn"))
                break
            if word & 1 != 1:
                # end bit ≠ 1：失锁（帧中段起采/时钟计数损坏级联）——报一次
                # framing 后逐位滑窗重锁；重锁要求 end=1 且 CRC 成立（R3/R4 按
                # 保留位形态），避免把帧体内的偶然 1→0 锁成伪帧
                if not episode:
                    events.append(SdioEvent(
                        "sdio.warn", times[i], times[i + length - 1],
                        f"帧不合法（end bit=0，word=0x{word:0{length // 4}X}）",
                        errors=["framing"], ann_class="warn"))
                episode = True
                i += 1
                continue
            ev = _emit(word, length, is_resp, prev_cmd, times[i], times[i + length - 1])
            if episode and not _locks(ev):
                i += 1
                continue
            events.append(ev)
            if is_resp:
                episode = False
            else:
                prev_cmd = (word >> 40) & 0x3F
                expect_r2 = prev_cmd in (2, 9, 10)
                episode = False
            i += length

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}


def _locks(ev: SdioEvent) -> bool:
    """失锁重锁判据：end bit 已验成立，再要求 CRC 可信（R3/R4 无 CRC 依形态）。"""
    return ev.kind != "sdio.warn" and ev.crc_ok is not False


def _emit(word: int, nbits: int, is_resp: bool, prev_cmd: int | None,
          t0: float, t1: float) -> SdioEvent:
    """一帧完整位流 → 事件；end bit ≠ 1 记 framing 并丢弃（重同步恢复点）。"""
    if word & 1 != 1:
        return SdioEvent("sdio.warn", t0, t1,
                         f"帧不合法（end bit=0，word=0x{word:0{nbits // 4}X}）",
                         errors=["framing"], ann_class="warn")
    crc_field = (word >> 1) & 0x7F
    if not is_resp:
        index, arg = (word >> 40) & 0x3F, (word >> 8) & 0xFFFFFFFF
        ok = crc7(word >> 8, 40) == crc_field
        name = _CMD_NAMES.get(index, "")
        label = f"CMD{index}{' ' + name if name else ''} = 0x{arg:08X}"
        return SdioEvent("sdio.command", t0, t1, label, errors=[] if ok else ["crc"],
                         ann_class="err" if not ok else "data",
                         index=index, arg=arg, crc_ok=ok)
    # 应答：上下文分类；无上下文按形态降级（索引 63 → r3，否则 r1）
    rtype = _RESP_CTX.get(prev_cmd) if prev_cmd is not None else None
    if rtype is None:
        rtype = "r3" if (word >> 40) & 0x3F == 0x3F else "r1"
    arg = (word >> 8) & 0xFFFFFFFF
    index = (word >> 40) & 0x3F
    ev = SdioEvent("sdio.response", t0, t1, "", rtype=rtype, index=index, arg=arg)
    if rtype == "r2":                       # 136 位：120 位寄存器内容 + 内部 CRC7
        payload = (word >> 8) & ((1 << 120) - 1)
        ev.payload = payload
        ev.crc_ok = crc7(payload, 120) == crc_field
        ev.errors = [] if ev.crc_ok else ["crc"]
        ev.ann_class = "err" if not ev.crc_ok else "data"
        ev.label = f"R2 CID/CSD = 0x{payload:030X}"
        return ev
    if rtype in ("r3", "r4"):               # [7:1] 为保留位，无 CRC 保护
        ev.crc_ok = None
        if rtype == "r3":
            ev.label = f"R3 OCR = 0x{arg:08X}"
        else:
            ev.label = (f"R4 ready={arg >> 31} nio={(arg >> 28) & 7} "
                        f"mem={(arg >> 27) & 1} s18a={(arg >> 24) & 1} "
                        f"OCR=0x{arg & 0xFFFFFF:06X}")
        return ev
    ev.crc_ok = crc7(word >> 8, 40) == crc_field
    ev.errors = [] if ev.crc_ok else ["crc"]
    ev.ann_class = "err" if not ev.crc_ok else "data"
    if rtype == "r5":
        ev.flags = (arg >> 8) & 0xFF
        ev.label = f"R5 flags=0x{ev.flags:02X} data=0x{arg & 0xFF:02X}"
    elif rtype == "r6":
        ev.rca = arg >> 16
        ev.label = f"R6 RCA=0x{ev.rca:04X} status=0x{arg & 0xFFFF:04X}"
    elif rtype == "r7":
        ev.label = (f"R7 voltage={(arg >> 16) & 0xF:04b} "
                    f"pattern=0x{(arg >> 8) & 0xFF:02X}")
    else:  # r1（R1b 的 busy 走 DAT0，命令线上与 R1 同形）
        ev.label = f"R1 CMD{index} status=0x{arg:08X}"
    return ev
