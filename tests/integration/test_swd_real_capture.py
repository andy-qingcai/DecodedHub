"""真实 SWD 采集回归（本机可选样本，skip-if-absent；docs/60-testing.md W12）。

样本：arm-dap 项目采集的 la_v5_check1.kvdat（KingstVIS，500 MSa/s，D0=SWCLK /
D1=SWDIO）——7 个 transfer：3× AP R 0x0=0x00000000、DP W 0x8=0x00000000、
AP W 0x4=0x12345678、AP R 0x4=0x00000000、末次 AP R 0x4=0x12345678。

偶校验极性回归（ARM IHI0031 B4.2.2：被校验位 1 的个数为奇 → 奇偶位=1，含
校验位总 1 数为偶）：线上 7/7 个请求校验位全部合法 → req-parity=0；目标侧
数据 0x00000000（0 个 1）线上校验位=0 合法，唯末次读 0x12345678（13 个 1，
线上校验位=0，偶约定应为 1）是**真实数据校验错误** → data-parity 恰 1 个。

该 kvdat 属本机采集样本、不随仓库分发：环境变量 ``DECODEHUB_SWD_REAL_KVDAT``
指向文件时才运行，否则 pytest.skip（同 test_kingst_kvdat_real.py 的
``_real_fixture`` 先例）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from decodehub.app import services
from decodehub.app.session import SessionState


def _real_swd_kvdat() -> Path:
    path = os.environ.get("DECODEHUB_SWD_REAL_KVDAT")
    if path and Path(path).is_file():
        return Path(path)
    pytest.skip(
        "optional unredistributed SWD kvdat capture absent; "
        "set DECODEHUB_SWD_REAL_KVDAT"
    )


def test_swd_real_capture_even_parity_polarity() -> None:
    path = _real_swd_kvdat()
    state = SessionState()

    services.ingest(state, str(path), None, None)
    services.lock_protocol(state, "swd", {}, source=None)
    services.run_decode(state, None, source=None)

    lock = next(iter(state.locks.values()))
    assert lock.channel_map == {"clk": "D0", "dio": "D1"}

    report = next(iter(state.reports.values()))
    events = report.events
    transfers = [e for e in events if e.kind == "swd.transfer"]

    # 7 个 transfer 全部 ACK=OK，字段与数据值不受校验错误影响（ADR-004）
    assert len(transfers) == 7
    assert all(t.ack == "ok" for t in transfers)
    assert [(t.apndp, t.rnw, t.addr, t.data) for t in transfers] == [
        (1, 1, 0x0, 0x00000000),
        (1, 1, 0x0, 0x00000000),
        (1, 1, 0x0, 0x00000000),
        (0, 0, 0x8, 0x00000000),   # DP W 0x8
        (1, 0, 0x4, 0x12345678),   # AP W 0x4
        (1, 1, 0x4, 0x00000000),
        (1, 1, 0x4, 0x12345678),   # 末次读：线上校验位=0，偶约定应为 1
    ]

    # 偶约定下请求校验全部合法（修复前奇约定曾误报 7/7）
    assert not [e for e in events if "req-parity" in e.errors]
    # data-parity 恰 1 个：仅末次读（真实数据校验错误；修复前漏报）
    dp = [e for e in transfers if "data-parity" in e.errors]
    assert len(dp) == 1 and dp[0] is transfers[-1]
    assert dp[0].data == 0x12345678
    # 全事件错误分布恰为这 1 个 data-parity，无其他错误码
    assert [er for e in events for er in e.errors] == ["data-parity"]
