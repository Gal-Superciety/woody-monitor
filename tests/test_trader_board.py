import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from core import trader_board as board


class TraderBoardTest(unittest.TestCase):
    def test_only_wallet_delta_counts(self):
        tx = {"sender": "alice", "status": "success", "results": [
            {"receiver": "pool", "function": "swapMultiTokensFixedInput"}],
            "operations": [{"identifier": "W", "action": "transfer", "receiver": receiver,
                            "sender": sender, "value": "12345678901234567890123"}
                           for sender, receiver in [("pool", "router"), ("router", "alice")]]}
        def delta():
            return board.trader_delta(tx, "W", {"pool"}, lambda wallet: True)
        self.assertEqual(delta(), 12345678901234567890123)
        tx["sender"] = "bob"
        self.assertEqual(delta(), 0)
        tx["sender"] = "alice"
        tx["function"] = "addLiquidity"
        self.assertEqual(delta(), 0)
        tx["results"] = []
        tx["function"] = "ESDTTransfer"
        self.assertEqual(delta(), 0)

    def test_periods(self):
        now = int(datetime(2027, 1, 1, 0, 0, tzinfo=board.BERLIN).timestamp())
        self.assertEqual(board.bounds(now, "month", True)[1], now)
        for mode in ("month", "14d"):
            self.assertEqual(board.bounds(now, mode, True)[1], board.bounds(now, mode)[0])

    def test_pages_retry_and_ranking(self):
        now = int(datetime(2026, 12, 3, tzinfo=board.BERLIN).timestamp())
        start = min(board.bounds(now, mode)[0] for mode in ("month", "14d"))
        roots = ["a", "a", "b", "c"]
        def page(s, e, offset):
            return [{"txHash": root, "timestamp": start + 1} for root in roots[offset:offset+2]]
        def tx(root):
            return {"txHash": root, "sender": "alice" if root != "c" else "bob",
                    "status": "success", "timestamp": start + 1}
        amounts = {"a": 4 * 10**18, "b": -3 * 10**18, "c": 5 * 10**18}
        with tempfile.TemporaryDirectory() as d, patch.object(board, "PAGE", 2):
            path = Path(d) / "index"
            with self.assertRaises(ValueError):
                board.sync(path, now, page, lambda r: None if r == "c" else tx(r), lambda t: 1)
            board.sync(path, now, page, tx, lambda t: amounts[t["txHash"]])
            output = board.report(path, now, "14d", False)
            self.assertIn("1. 7 WOODY · 2 swaps\nalice", output)
            self.assertIn("2. 5 WOODY · 1 swaps\nbob", output)
            self.assertIn("Provisional", output)
