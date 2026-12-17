import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import multiversx as bot


@pytest.mark.parametrize(
    ("kind", "targets", "failures", "outcome"),
    [
        ("SELL", [], [], "SKIP | reason=NO_TARGETS"),
        ("SELL", ["private", "group"], [True, True], "FAILED | reason=TELEGRAM_REJECTED_OR_UNCONFIRMED"),
        ("SELL", ["private", "group"], [True, False], "PARTIAL"),
        ("SELL", ["private", "group"], [False, False], "SENT"),
        ("LIQUIDITY_ADDED", ["group"], [False], "SENT"),
        ("LIQUIDITY_REMOVED", [], [], "SKIP | reason=NO_TARGETS"),
    ],
)
def test_root_dispatch_logs_only_confirmed_sends(monkeypatch, caplog, kind, targets, failures, outcome):
    root = "regression"
    record = {"root_hash": root, "type": kind, "swap_usd_value": 44.33}
    send = AsyncMock(side_effect=[RuntimeError("test rejection") if f else object() for f in failures])
    ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send))
    for name, value in {
        "ROOT_PENDING": {root: {"created": 0, "updated": 0}},
        "ROOT_PROCESSED": set(),
        "ROOT_IN_PROGRESS": set(),
        "PROCESS_PENDING_LOCK": None,
        "LAST_ALERT_SENT_AT": 0,
        "LAST_TX_PROCESSED": None,
        "LAST_ROOT_PROCESSED_AT": 0,
        "LAST_WOODY_TX_AT": 0,
        "get_tx_details_cached": Mock(return_value={"txHash": root}),
        "classify_tx": Mock(return_value=record),
        "update_volume_state": Mock(),
        "build_message": Mock(return_value="Test message"),
        "update_last_alert": Mock(),
        "choose_image": Mock(return_value=""),
        "_alert_threshold_met": Mock(return_value=True),
        "chat_targets": Mock(return_value=targets),
        "file_exists": Mock(return_value=False),
    }.items():
        monkeypatch.setattr(bot, name, value)
    with caplog.at_level("INFO"):
        async def run_twice():
            await bot.process_pending_roots(ctx)
            await bot.process_pending_roots(ctx)
        asyncio.run(run_twice())
    accepted = len(targets) - sum(failures)
    expected = f"ALERT {outcome} | root={root} type={kind} attempted={len(targets)} accepted={accepted}"
    assert caplog.messages.count(expected) == 1
    assert sum(m.startswith("ALERT SENT |") for m in caplog.messages) == (outcome == "SENT")
    assert send.await_count == len(targets)
    assert bool(bot.LAST_ALERT_SENT_AT) == bool(accepted)
