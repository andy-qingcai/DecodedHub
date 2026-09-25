"""A429 事件类型（spi/i2s 先例：单类多 kind，ADR-026 迁入协议目录惯例）。"""

from __future__ import annotations

from dataclasses import dataclass

from ...events import DecodedEvent


@dataclass
class A429Event(DecodedEvent):
    """a429.word / a429.warn 共用载体（单类多 kind，spi 先例）。

    a429.word 携带一个 32 位定长字的解析结果；a429.warn 用于速率混杂告警、
    字间隔不足与线对电平非法等总线级异常（不归属任何单个字）。

    字段命名注意：基座已有 ``label: str``（呈现列），429 的 label 字段命名
    为 ``label_id: int``（八进制呈现经 present.csv_columns 的 ``label_oct`` 列）。
    """

    label_id: int = 0     # label（字位 1–8，线上 MSB 先行，已反转；八进制呈现如 205o）
    sdi: int = 0          # SDI（字位 9–10，线上 LSB 先行，0–3）
    data: int = 0         # data 原始 19 位（字位 11–29，线上 LSB 先行）
    ssm: int = 0          # SSM（字位 30–31，线上 LSB 先行，0–3）
    parity_ok: bool = True  # P（字位 32）奇校验结果；告警事件无语义（恒 True）
