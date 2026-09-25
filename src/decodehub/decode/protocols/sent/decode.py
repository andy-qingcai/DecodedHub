"""SENT（SAE J2716 单边沿 nibble 传输）被动解码器；原理见同目录 README.md。

协议事实（SAE J2716 快通道）：
- 单线、下拉开漏、空闲高电平；**边沿间隔编码**——nibble 由相邻两次下降沿的
  间隔定义：sync = 56 tick；数据/CRC nibble = (12 + value) tick（value 0–15 →
  12–27 tick）；pause pulse ≥ 300 tick（帧尾可选）。下降沿本身是 ≈1 tick 宽的
  低脉冲，nibble 之间为高电平；
- 帧结构：sync(56) → status nibble → 6 个 data nibble（24 bit，MSB nibble
  first）→ CRC-4 nibble → 可选 pause；
- CRC-4：多项式 x⁴+x³+x²+1（约简 1101）、初值 0101、对 status+6 data nibble
  逐 nibble（每 nibble MSB 位先行）计算、最终取反（逐步算法见 README/本文件
  ``crc4_sent``）。

解码错误是事件字段（ADR-004）：invalid_nibble / crc / no_pause / truncated。
恢复点：无效间隔使当前帧作废，回到「等待下一个 56 tick sync」重新同步；该无
效间隔本身可能是下一帧的 sync（56 tick），当帧立即据此恢复。
"""

from __future__ import annotations

from typing import Any

from ....shared.waves import DigitalWave
from .events import SentEvent
from ...graph import Param
from ...registry import register
from ...schema import register_error_codes


register_error_codes({"invalid_nibble", "no_pause"})

SYNC_TICKS = 56       # sync/calibration pulse（tick 数）
NIBBLE_BASE = 12      # 数据/CRC nibble = 12 + value tick（value 0–15）
PAUSE_TICKS = 300     # pause pulse 下限（tick 数）
# 容差上限：须保证 12..27 / 56 / 300 三档间隔窗口互不重叠
# （27·(1+t) < 56·(1−t) ⟹ t < 0.349；56·(1+t) < 300·(1−t) ⟹ t < 0.685）
MAX_TOLERANCE = 0.34

# CRC-4 小表 = 初值 0 的 LFSR 连移 4 拍（Allegro AN296177 SENT4 SML-TABLE 同源，
# 与 J2716 官方 256 项大表 Input=0 列一致）；逐 nibble：crc = SHIFT4[crc] ^ nibble
_SHIFT4 = (0, 13, 7, 10, 14, 3, 9, 4, 1, 12, 6, 11, 15, 2, 8, 5)


def crc4_sent(status: int, data_nibbles) -> int:
    """SAE J2716 CRC-4：初值 0101，对 status+6 data nibble 逐 nibble 计算
    （每 nibble MSB 位先行），最终取反。data_nibbles 为 6 个 0–15 值。"""
    crc = 0x5
    for nib in (status, *data_nibbles):
        crc = _SHIFT4[crc & 0xF] ^ (int(nib) & 0xF)
    return crc ^ 0xF


def _bits_val(nibbles) -> int:
    v = 0
    for n in nibbles:
        v = (v << 4) | (n & 0xF)
    return v


@register
class SentDecodeNode:
    TYPE = "sent_decode"
    INPUTS = {"in": "digital"}
    OUTPUTS = {"out": "events"}
    PARAMS = {
        "sent": Param("str", default="", doc="SENT 信号通道名（空 = 第一个通道）"),
        "tick_s": Param("float_pos", default=3e-6,
                        doc="tick 周期秒（典型 3µs；仅用于 sync 狩猎窗口，"
                            "帧内按 sync 实测周期校准）"),
        "tolerance": Param("float", default=0.2, lo=0.01, hi=MAX_TOLERANCE,
                           doc="间隔相对容差（±20% 典型；上限 0.34 保证 "
                               "sync/nibble/pause 三档窗口不重叠）"),
        "require_pause": Param("bool", default=False,
                               doc="要求帧尾 pause pulse（缺失 → no_pause 错误字段）"),
    }

    def run(self, inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        wave: DigitalWave = inputs["in"]
        names = list(wave.channels)
        name = params["sent"] or (names[0] if names else "")
        if not name or name not in names:
            raise ValueError(f"通道 {name!r} 不存在；可用: {names}")
        tick_s = float(params["tick_s"])
        tol = float(params["tolerance"])
        if tick_s <= 0:
            raise ValueError(f"tick_s 必须为正，得到 {tick_s}")
        if not 0.0 < tol < MAX_TOLERANCE:
            raise ValueError(
                f"tolerance 须在 (0, {MAX_TOLERANCE}) 内，得到 {tol}"
                f"（否则 sync/nibble/pause 间隔窗口重叠）")
        require_pause = bool(params["require_pause"])

        # ---- 跳变驱动（ADR-005）：SENT 只关心下降沿（低脉冲起点） ----
        e_t, e_lv = wave.edge_stream(name)
        falls = [float(t) for t, lv in zip(e_t, e_lv) if lv == 0]

        events: list[SentEvent] = self._decode(falls, float(wave.t_end),
                                               tick_s, tol, require_pause)
        events.sort(key=lambda e: (e.t_start, e.t_end))
        return {"out": events}

    # ------------------------------------------------------------------

    def _decode(self, falls: list[float], t_end: float, tick_s: float,
                tol: float, require_pause: bool) -> list[SentEvent]:
        events: list[SentEvent] = []
        n = len(falls)

        def near(w: float, ticks: float, t_ref: float) -> bool:
            return abs(w - ticks * t_ref) <= tol * ticks * t_ref

        i = 0
        while i <= n - 2:
            w = falls[i + 1] - falls[i]
            # sync 狩猎窗口按标称 tick_s 判定；帧内 tick 周期以 sync 实测值
            # 校准（T_use）——发端钟差/采样抖动被逐帧吸收
            if not near(w, SYNC_TICKS, tick_s):
                i += 1
                continue
            t_use = w / SYNC_TICKS

            # 收集 8 个 nibble（status + 6 data + CRC）
            nibs: list[tuple[int, float, float, float]] = []  # (value, t0, t1, ticks)
            k = i + 1
            invalid_at: int | None = None
            while k <= n - 2 and len(nibs) < 8:
                wk = falls[k + 1] - falls[k]
                v = _nibble_value(wk, t_use, tol)
                if v is None:
                    invalid_at = k
                    break
                nibs.append((v, falls[k], falls[k + 1], wk / t_use))
                k += 1

            for idx, (v, t0, t1, tk) in enumerate(nibs):
                events.append(SentEvent(
                    "sent.nibble", t0, t1, f"n{idx}=0x{v:X}",
                    ann_class="data", index=idx, value=v, ticks=round(tk, 3)))

            if invalid_at is not None:
                kb = invalid_at
                wk = falls[kb + 1] - falls[kb]
                events.append(SentEvent(
                    "sent.warn", falls[kb], falls[kb + 1],
                    f"无效间隔 {wk / t_use:.1f}t（帧作废，重同步）",
                    errors=["invalid_nibble"], ann_class="warn"))
                # 恢复点：该无效间隔本身可能是下一帧的 56 tick sync
                i = kb if near(wk, SYNC_TICKS, tick_s) else kb + 1
                continue
            if len(nibs) < 8:
                events.append(SentEvent(
                    "sent.warn", falls[-1], t_end,
                    f"帧不完整（采集尾截断，已收 {len(nibs)} nibble）",
                    errors=["truncated"], ann_class="warn"))
                break

            # 帧完整：组装语义 + CRC-4 校验（数值照常解出，ADR-004）
            status = nibs[0][0]
            data24 = _bits_val([v for v, *_ in nibs[1:7]])
            crc_rx = nibs[7][0]
            crc_ok = crc4_sent(status, [v for v, *_ in nibs[1:7]]) == crc_rx
            errors = ["crc"] if not crc_ok else []

            # pause 判定：CRC 后的间隔 ≥ 300 tick（容差下限）；采集尾以 t_end
            # 为视界——不足 300 tick 即无法证实，require_pause 时保守按缺失标注
            k_end = k  # CRC 间隔终点（下一 pulse 的下降沿）
            pause = False
            if k_end <= n - 2:
                wp = falls[k_end + 1] - falls[k_end]
                if wp >= (1 - tol) * PAUSE_TICKS * t_use:
                    pause = True
                    nxt = k_end + 1        # pause 间隔已消费
                else:
                    nxt = k_end            # 该间隔本身可能是下一帧 sync
            else:
                pause = (t_end - falls[k_end]) >= (1 - tol) * PAUSE_TICKS * t_use
                nxt = n
            if require_pause and not pause:
                errors.append("no_pause")

            events.append(SentEvent(
                "sent.frame", falls[i], falls[k_end],
                f"S{status} 0x{data24:06X} CRC {'OK' if crc_ok else 'FAIL'}",
                errors=errors, ann_class="err" if errors else "data",
                status=status, data=data24, crc=crc_rx, crc_ok=crc_ok,
                pause=pause))
            i = nxt
        return events


def _nibble_value(w: float, t_tick: float, tol: float) -> int | None:
    """间隔 → nibble 值 0–15；不属于 12–27 tick 档返回 None。

    相邻 tick 档的 ±tol 容差带互相重叠，故按最近 tick 数量化（k=round(w/T)），
    再用 ±tol 门限拒绝远离任何整数档的间隔（如 pause/垃圾脉冲）。
    """
    if w <= 0:
        return None
    k = int(round(w / t_tick))
    if k < NIBBLE_BASE or k > NIBBLE_BASE + 15:
        return None
    if abs(w - k * t_tick) > tol * k * t_tick:
        return None
    return k - NIBBLE_BASE
