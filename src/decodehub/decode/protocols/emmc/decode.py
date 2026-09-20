"""eMMC（JEDEC JESD84）被动解码器。

协议事实（JESD84-B51 §7 帧格式；与 SD 物理层规范同源）：
- 三类线：CLK（host 驱动时钟）、CMD（双向命令/响应）、DAT0..7（双向数据，
  总线宽度 1/4/8）；发送方下降沿驱动、接收方上升沿采样（``sample_edge`` 可反选）；
- 命令帧 48 位（MSB 先行）：start=0 + tx=1(host) + 索引 6 + 参数 32 +
  CRC7 + end=1；短响应同构（tx=0，索引在位 45:40）：R1/R1b/R3/R4/R5；
- R2 长响应 136 位（CMD2/CMD9/CMD10）：start + tx=0 + CID/CSD 寄存器位
  [127:1]（127 位）+ CRC7 + end；线 CRC 未定义校验语义，不校验（寄存器自带
  CRC7 已含在内容中）；
- CRC7：poly x^7+x^3+x^0（0x09），覆盖 start..参数（R2 为 127 位内容）；
  锚定向 CMD0（0x40 00…00）→ 0x4A（线上末字节 0x95）；
- 数据块 LSB 先行：字节 n 的第 k 位落在 DAT[k mod w]、第 (8n+k)//w 个数据
  时钟；宽总线每线独立 CRC16（poly 0x1021，初值 0），块前各线 start=0、
  块后各线 16 拍 CRC16 + end=1；
- 写数据块之后设备在 DAT0 回 3 拍状态 token（010=accepted / 101=crc 错 /
  110=写错），随后 DAT0 低电平示忙；R1b 命令（CMD12 及写/擦除类）响应后
  同样以 DAT0 低电平示忙。

解码错误是事件字段（ADR-004）：crc / form / truncated / wr-error。解码永不
中断；恢复点 = CMD 下一帧起始位（帧间 CMD 空闲为高，天然重同步）或数据相
下一块起始位（块长由 ``block_len`` 参数决定，逐块重新对齐）。CMD 帧方向位
之后由最近主机命令推断帧长（CMD2/9/10 → 136 位 R2），采集起点落在帧中部
的残帧按 crc/form 诚实标注（CAN CA10 先例）。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import EmmcEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"form", "wr-error"})

# 命令名（JESD84 常用子集；未知索引留空，label 只给编号）
_CMD_NAMES = {
    0: "GO_IDLE_STATE", 1: "SEND_OP_COND", 2: "ALL_SEND_CID", 3: "SET_RELATIVE_ADDR",
    4: "SET_DSR", 5: "SLEEP_AWAKE", 6: "SWITCH", 7: "SELECT_DESELECT_CARD",
    8: "SEND_EXT_CSD", 9: "SEND_CSD", 10: "SEND_CID", 12: "STOP_TRANSMISSION",
    13: "SEND_STATUS", 14: "BUSTEST_R", 15: "GO_INACTIVE_STATE",
    16: "SET_BLOCKLEN", 17: "READ_SINGLE_BLOCK", 18: "READ_MULTIPLE",
    19: "BUSTEST_W", 21: "SEND_TUNING_BLOCK", 23: "SET_BLOCK_COUNT",
    24: "WRITE_SINGLE_BLOCK", 25: "WRITE_MULTIPLE", 27: "PROGRAM_CSD",
    28: "SET_WRITE_PROT", 29: "CLR_WRITE_PROT", 30: "SEND_WRITE_PROT",
    35: "ERASE_GROUP_START", 36: "ERASE_GROUP_END", 38: "ERASE",
    42: "LOCK_UNLOCK", 56: "GEN_CMD",
}
# R2 长响应（136 位）命令
_LONG_RESP_CMDS = frozenset({2, 9, 10})
# R1b：响应后 DAT0 低电平示忙（写数据类 CMD24/25 的忙在状态 token 之后，
# 由 token 完成武装，不入此表）
_R1B_CMDS = frozenset({5, 12, 28, 29, 30, 35, 36, 38, 42})
# 携带数据相的命令：方向 → 索引集（CMD6 的方向由参数 access 位细化）
_DATA_READ = frozenset({8, 14, 17, 18, 21})
_DATA_WRITE = frozenset({19, 24, 25})
# CMD6 access 位（arg[29:24]）：010010 读 EXT_CSD（512B）；011110 写 1 字节
_CMD6_ACCESS_READ = 0b010010
_CMD6_ACCESS_WRITE = 0b011110

_CRC7_POLY = 0x09
_CRC16_POLY = 0x1021
_STATUS_TOKENS = {(0, 1, 0): "ok", (1, 0, 1): "crc", (1, 1, 0): "wrerr"}


def crc7(bits) -> int:
    """eMMC CRC7（poly 0x09，无反射，MSB 先行位流）。"""
    crc = 0
    for bit in bits:
        top = ((crc >> 6) & 1) ^ (bit & 1)
        crc = ((crc << 1) & 0x7F) ^ (_CRC7_POLY if top else 0)
    return crc


def crc16_step(crc: int, bit: int) -> int:
    """eMMC 数据 CRC16 单拍推进（poly 0x1021，初值 0，每条 DAT 线独立）。"""
    top = ((crc >> 15) & 1) ^ (bit & 1)
    return ((crc << 1) & 0xFFFF) ^ (_CRC16_POLY if top else 0)


def _msb(bits) -> int:
    """采样序（MSB 先行）位列表 → 整数。"""
    v = 0
    for b in bits:
        v = (v << 1) | (b & 1)
    return v


def _data_phase_of(index: int, arg: int, block_len: int) -> tuple[str, int] | None:
    """命令完成后的数据相声明：(方向, 块字节数)；无数据相返回 None。

    块长对被动端不可知（由先行的 CMD16 设定），除 CMD8 固定读 512B EXT_CSD、
    CMD19/CMD6-写为单字节外一律取 ``block_len`` 参数。
    """
    if index in _DATA_READ:
        return ("r", 512 if index == 8 else block_len)
    if index in _DATA_WRITE:
        return ("w", 1 if index == 19 else block_len)
    if index == 6:
        access = (arg >> 24) & 0x3F
        if access == _CMD6_ACCESS_READ:
            return ("r", 512)
        if access == _CMD6_ACCESS_WRITE:
            return ("w", 1)
    return None


@register
class EmmcDecodeNode:
    TYPE = "emmc_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "clk": Param("str", default="", doc="CLK 通道名（空 = 第 1 通道）"),
        "cmd": Param("str", default="", doc="CMD 通道名（空 = 第 2 通道）"),
        "dat0": Param("str", default="", doc="DAT0 通道名（空 = 不解码数据相）"),
        "dat1": Param("str", default="", doc="DAT1 通道名（需与 DAT0 连续映射）"),
        "dat2": Param("str", default="", doc="DAT2 通道名（需与 DAT0 连续映射）"),
        "dat3": Param("str", default="", doc="DAT3 通道名（需与 DAT0 连续映射）"),
        "dat4": Param("str", default="", doc="DAT4 通道名（8 位总线时与 DAT0..3 连续）"),
        "dat5": Param("str", default="", doc="DAT5 通道名（8 位总线时与 DAT0..3 连续）"),
        "dat6": Param("str", default="", doc="DAT6 通道名（8 位总线时与 DAT0..3 连续）"),
        "dat7": Param("str", default="", doc="DAT7 通道名（8 位总线时与 DAT0..3 连续）"),
        "sample_edge": Param("enum", default="rising", choices=("rising", "falling"),
                             doc="CMD/DAT 采样时钟沿（标准为上升沿）"),
        "block_len": Param("int", default=512, lo=1, hi=1 << 24,
                           doc="数据块字节数（CMD16 语义，被动端不可知；"
                               "CMD8 读 EXT_CSD 固定 512）"),
        "busy_clocks": Param("int", default=8, lo=1, hi=1 << 24,
                             doc="DAT0 连续低 ≥N 时钟判为忙（emmc.busy）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        clk = params["clk"] or (names[0] if names else "")
        cmd = params["cmd"] or (names[1] if len(names) > 1 else "")
        dats = [params[f"dat{k}"] for k in range(8)]
        # 宽度 = 从 DAT0 起连续映射的最长前缀（dat1 无 dat0 属配置错误）
        width = 0
        for k in range(7, -1, -1):
            if dats[k]:
                width = k + 1
                break
        if width and not dats[0]:
            raise ValueError("DAT 线必须从 DAT0 起连续映射（如 DAT0..3）；"
                             "只映射高位线无法重建字节流")
        for n in (clk, cmd, *[d for d in dats if d]):
            if n not in names:
                raise ValueError(f"通道 {n!r} 不存在；可用: {names}")
        if not cmd:
            raise ValueError("缺少 CMD 通道；eMMC 需要 CLK + CMD 两个数字通道")
        seen: set[str] = set()
        for n in (clk, cmd, *[d for d in dats if d]):
            if n in seen:
                raise ValueError(f"通道 {n!r} 不能同时承担两个角色")
            seen.add(n)

        target = 1 if params["sample_edge"] == "rising" else 0
        clk_t, clk_lv = wave.edge_stream(clk)
        sample_times = clk_t[clk_lv == target]
        block_len = int(params["block_len"])
        busy_thr = int(params["busy_clocks"])
        dat_names = dats[:width]

        events: list[EmmcEvent] = []

        # ---- CMD 帧解析状态（帧间 CMD 空闲为高，起始位天然重同步） -----------
        fbits: list[int] = []            # 已采样位（采样序 = MSB 先行）
        f_len = 0                        # 帧总长；-2 = 已见 start、待方向位定长
        f_t0 = 0.0
        last_host_idx = -1               # 最近主机命令（推断响应长/忙/数据相）
        last_host_arg = 0                # 其参数（判数据相有无）

        # ---- 数据相解析状态 --------------------------------------------------
        d_state = "idle"                 # idle / wait / bits / crc / end / status
        d_dir, d_nbytes = "", 0          # 武装的数据相方向与块字节数
        d_multi = False                  # CMD18/CMD25：块后回 wait
        d_stop = False                   # CMD12 到达：当前块后停
        d_t0 = 0.0
        d_buf = bytearray(0)
        d_bit = 0                        # 已消费的数据时钟数（每时钟 width 位）
        d_crc: list[int] = []            # 每线 CRC16 推进状态
        d_crc_recv: list[list[int]] = []
        d_crc_flags: list[bool] = []
        d_end_ok = True
        d_status_bits: list[int] = []
        d_block_no = 0

        # ---- 忙监视（DAT0 低电平游程） ----------------------------------------
        busy_run, busy_t0 = 0, 0.0
        busy_armed = False
        last_t = wave.t_start

        def arm_data(index: int, arg: int) -> None:
            nonlocal d_state, d_dir, d_nbytes, d_multi, d_stop, d_block_no
            nonlocal busy_armed
            phase = _data_phase_of(index, arg, block_len)
            if phase is None or not width:
                return
            d_state = "wait"
            d_dir, d_nbytes = phase
            d_multi = index in (18, 25)
            d_stop = False
            d_block_no = 0
            busy_armed = False   # 新数据相武装：先前 R1b 的忙监视作废（若未兑现）

        def emit_data(t1: float, n_recv: int | None, truncated: bool) -> None:
            """发出一个数据块事件；n_recv=None = 全块。截断时 CRC 未完成校验，
            不作主张（crc_ok=True，CAN CA 先例）。"""
            nonlocal d_state, d_block_no
            errors: list[str] = []
            if truncated:
                crc_ok = True
                errors.append("truncated")
            else:
                crc_ok = all(d_crc_flags) and d_end_ok
                if not crc_ok:
                    errors.append("crc")
            status = ""
            if d_dir == "w" and len(d_status_bits) == 3:
                status = _STATUS_TOKENS.get(tuple(d_status_bits), "")
                if status in ("crc", "wrerr"):
                    errors.append("wr-error")
            body = d_buf if n_recv is None else d_buf[:n_recv]
            verb = "READ" if d_dir == "r" else "WRITE"
            label = f"{verb} blk{d_block_no} {len(body)}B"
            if status:
                label += f" [{status}]"
            events.append(EmmcEvent(
                "emmc.data", d_t0, t1, label,
                errors=errors,
                ann_class="data" if not errors else "err",
                direction=d_dir, width=width, data_bytes=list(body),
                status=status, block_no=d_block_no,
                crc_ok=crc_ok and not truncated,
            ))
            d_block_no += 1
            d_state = "idle"

        for st in sample_times:
            t = float(st)
            last_t = t

            # ---- CMD 帧状态机 ---------------------------------------------------
            cbit = wave.level_at(cmd, t)
            if f_len == 0:
                if not cbit:              # start 位（CMD 空闲为高）
                    f_len, fbits, f_t0 = -2, [cbit], t
            else:
                fbits.append(cbit)
                if f_len == -2 and len(fbits) == 2:
                    if fbits[1] == 1 or last_host_idx in _LONG_RESP_CMDS:
                        f_len = 136 if fbits[1] == 0 else 48
                    else:
                        f_len = 48
                elif f_len > 0 and len(fbits) == f_len:
                    if fbits[1] == 1:     # 主机命令帧
                        index = _msb(fbits[2:8])
                        arg = _msb(fbits[8:40])
                        crc_ok = crc7(fbits[:40]) == _msb(fbits[40:47])
                        end_ok = fbits[47] == 1
                        errors = ([] if crc_ok else ["crc"])
                        if not end_ok:
                            errors.append("form")
                        name = _CMD_NAMES.get(index, "")
                        events.append(EmmcEvent(
                            "emmc.cmd", f_t0, t,
                            f"CMD{index}" + (f" {name}" if name else "")
                            + f" arg=0x{arg:08X}",
                            errors=errors,
                            ann_class="data" if not errors else "err",
                            index=index, arg=arg, crc_ok=crc_ok and end_ok))
                        if index == 12 and d_state in ("bits", "crc", "end"):
                            d_stop = True    # 当前块收尾后停
                        if d_state == "wait":
                            d_state = "idle"  # 块间到来的主机命令终止块流
                        last_host_idx, last_host_arg = index, arg
                        arm_data(index, arg)
                    else:                 # 设备响应帧
                        if f_len == 136:  # R2：127 位内容 + 未校验的线 CRC7
                            payload = _msb(fbits[2:129]) << 1   # LSB=0 → 128 位寄存器
                            events.append(EmmcEvent(
                                "emmc.resp", f_t0, t,
                                f"R2 0x{payload:032X}",
                                ann_class="data", is_long=True,
                                data_bytes=list(payload.to_bytes(16, "big"))))
                        else:
                            index = _msb(fbits[2:8])
                            word = _msb(fbits[8:40])
                            crc_ok = crc7(fbits[:40]) == _msb(fbits[40:47])
                            end_ok = fbits[47] == 1
                            errors = ([] if crc_ok else ["crc"])
                            if not end_ok:
                                errors.append("form")
                            events.append(EmmcEvent(
                                "emmc.resp", f_t0, t,
                                f"Rsp idx={index} 0x{word:08X}",
                                errors=errors,
                                ann_class="data" if not errors else "err",
                                index=index, word=word, crc_ok=crc_ok and end_ok))
                            # R1b 忙在响应后示出；但写/擦数据类命令的忙在
                            # 数据相状态 token 之后才出现，此处不武装，
                            # 否则写块起始位（同为全线低）会被忙守卫吞掉
                            if (last_host_idx in _R1B_CMDS
                                    and _data_phase_of(last_host_idx,
                                                       last_host_arg,
                                                       block_len) is None):
                                busy_armed = True
                    f_len, fbits = 0, []

            # ---- 数据相状态机 ---------------------------------------------------
            if width:
                levels = [wave.level_at(d, t) for d in dat_names]
                if d_state == "wait":
                    # 起始位 = 所有活跃 DAT 线同时为 0，且无未兑现的忙监视：
                    # R1b 忙（宽 1 时同为全线低）之后协议上不接数据相，
                    # 忙游程不算块起始（R1b+数据相不同时出现的规格事实）
                    if not any(levels) and not busy_armed:
                        d_state = "bits"
                        d_t0 = t
                        d_buf = bytearray(d_nbytes)
                        d_bit = 0
                        d_crc = [0] * width
                        d_end_ok = True
                elif d_state == "bits":
                    for k, lv in enumerate(levels):
                        i = d_bit * width + k
                        if i < d_nbytes * 8:
                            d_buf[i >> 3] |= lv << (i & 7)
                        d_crc[k] = crc16_step(d_crc[k], lv)
                    d_bit += 1
                    if d_bit * width >= d_nbytes * 8:
                        d_state = "crc"
                        d_crc_recv = [[] for _ in range(width)]
                elif d_state == "crc":
                    for k, lv in enumerate(levels):
                        d_crc_recv[k].append(lv)
                    if len(d_crc_recv[0]) == 16:
                        d_crc_flags = [_msb(d_crc_recv[k]) == d_crc[k]
                                       for k in range(width)]
                        d_state = "end"
                elif d_state == "end":
                    d_end_ok = all(levels)
                    if d_dir == "r":
                        emit_data(t, None, False)
                        if d_multi and not d_stop:
                            d_state = "wait"
                    else:
                        d_state = "status"
                        d_status_bits = []
                elif d_state == "status":
                    d_status_bits.append(levels[0])
                    if len(d_status_bits) == 3:
                        emit_data(t, None, False)
                        busy_armed = True   # 写编程忙从 token 后开始
                        if d_multi and not d_stop:
                            d_state = "wait"

            # ---- 忙监视（DAT0 低游程；数据位流/未映射时跳过） --------------------
            if width and (busy_armed or busy_run):
                if wave.level_at(dat_names[0], t) == 0:
                    if busy_run == 0:
                        busy_t0 = t
                    busy_run += 1
                elif busy_run:
                    # armed 且尚未见低电平（R1b 响应后的 NAC 间隙为高）时继续等待
                    if busy_run >= busy_thr:
                        events.append(EmmcEvent(
                            "emmc.busy", busy_t0, t, f"BUSY {busy_run} clocks",
                            ann_class="warn", clocks=busy_run))
                    busy_run = 0
                    busy_armed = False

        # ---- 采集尾截断（ADR-004：缺陷是字段不是异常） ---------------------------
        if f_len != 0:
            events.append(EmmcEvent(
                "emmc.warn", f_t0, last_t, f"帧截断（{len(fbits)}/{abs(f_len)} 位）",
                errors=["truncated"], ann_class="warn"))
        if d_state in ("bits", "crc", "end"):
            n_recv = (d_bit * width + 7) // 8 if d_state == "bits" else d_nbytes
            emit_data(last_t, n_recv, True)
        elif d_state == "status":
            emit_data(last_t, d_nbytes, True)
        if busy_run >= busy_thr:
            events.append(EmmcEvent(
                "emmc.busy", busy_t0, last_t, f"BUSY {busy_run} clocks",
                ann_class="warn", clocks=busy_run))

        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}
