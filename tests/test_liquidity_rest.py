"""REST liquidity discovery must not touch the live queue in shadow mode."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import liquidity_rest as rest
from core import multiversx as bot


ROOT = "6fd47d064d2bb95bce33ed6e816f4a546b9c0a2f21b301db1b3d04ea1d35b7b3"
NEGATIVE = "a5037650b17a93451651c64ba373e511dfa8f08fd297597f55846a50d3534523"
STAMP = 1797417637
ROW = {"txHash": ROOT, "timestamp": STAMP, "function": "addLiquidity"}


def test_rest_positive_and_socket_only_negative():
    # The official WOODY-token feed excludes the nearby XGLD/WEGLD add.
    roots = rest.scan(lambda *_: [ROW], STAMP - 1, STAMP + 1)
    assert roots == (ROOT,)
    assert rest.missing(roots, {NEGATIVE}, set(), set()) == (ROOT,)


def test_dedup_and_overlap():
    scr = dict(ROW, originalTxHash=ROOT, txHash="b" * 64)
    roots = rest.scan(lambda *_: [ROW, scr], STAMP, STAMP + 1)
    assert roots == (ROOT,)
    for observed in (({ROOT}, {}, {}), ({}, {ROOT}, {}), ({}, {}, {ROOT})):
        assert rest.missing(roots, *observed) == ()


def test_fails_closed_at_page_cap_and_bad_page():
    assert rest.scan(lambda *_: [ROW] * rest.PAGE, STAMP, STAMP + 1) is None
    assert rest.scan(lambda *_: [{"timestamp": STAMP, "txHash": "bad"}], STAMP, STAMP + 1) is None
    assert rest.scan(lambda *_: None, STAMP, STAMP + 1) is None


def test_window_restart_boundary():
    assert rest.bounds(STAMP + rest.LAG + 30, STAMP + 1) == (STAMP + 1, STAMP + 30)
    assert rest.scan(lambda *_: [ROW], STAMP + 1, STAMP + 30) == ()


def test_alert_job_dispatch_controls(monkeypatch):
    outbound = Mock()
    monkeypatch.setattr(bot, "add_root", outbound)
    monkeypatch.setattr(bot, "get_json", lambda *args, **kw: [ROW])
    monkeypatch.setattr(bot.time, "time", lambda: STAMP + rest.LAG + 30)
    monkeypatch.setattr(bot, "ROOT_PENDING", {})
    monkeypatch.setattr(bot, "ROOT_PROCESSED", set())
    monkeypatch.setattr(bot, "ROOT_IN_PROGRESS", set())
    def run(mode):
        context = SimpleNamespace(job=SimpleNamespace(data=(mode, STAMP - 1)))
        asyncio.run(bot.liquidity_rest_discovery_job(context))
    run("off")
    run("shadow")
    outbound.assert_not_called()
    run("live")
    outbound.assert_called_once_with(ROOT)
    bot.ROOT_PENDING[ROOT] = {}
    run("live")
    outbound.assert_called_once_with(ROOT)

def test_alert_job_caps_fallback_queue(monkeypatch):
    outbound = Mock()
    monkeypatch.setattr(bot, "add_root", outbound)
    rows = [dict(ROW, txHash=f"{i:064x}") for i in range(12)]
    monkeypatch.setattr(bot, "get_json", lambda *args, **kw: rows)
    monkeypatch.setattr(bot.time, "time", lambda: STAMP + rest.LAG + 30)
    monkeypatch.setattr(bot, "ROOT_PENDING", {})
    monkeypatch.setattr(bot, "ROOT_PROCESSED", set())
    monkeypatch.setattr(bot, "ROOT_IN_PROGRESS", set())
    context = SimpleNamespace(job=SimpleNamespace(data=("live", STAMP - 1)))
    asyncio.run(bot.liquidity_rest_discovery_job(context))
    assert outbound.call_count == rest.MAX_ENQUEUE
    outbound.reset_mock()
    bot.ROOT_PENDING.update({f"{i + 100:064x}": {} for i in range(rest.PENDING_LIMIT)})
    asyncio.run(bot.liquidity_rest_discovery_job(context))
    outbound.assert_not_called()
