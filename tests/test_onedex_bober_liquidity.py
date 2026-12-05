"""Liquidity and indicative LP rewards coverage for OneDex WOODY/BOBER."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import multiversx as m


def test_onedex_bober_public_quote_verifies_exact_pair_and_tokens():
    expected_pair = m.ONEDEX_POOL_ADDRESS + "-WOODYBOBER-1a1703"
    payload = {"pairs": [
        {
            "chainId": "multiversx",
            "dexId": "onedex",
            "pairAddress": expected_pair,
            "baseToken": {"address": m.WOODY},
            "quoteToken": {"address": m.BOBER},
            "liquidity": {"base": 58447, "quote": 57006},
        },
        {
            "chainId": "multiversx",
            "dexId": "otherdex",
            "pairAddress": expected_pair,
            "baseToken": {"address": m.WOODY},
            "quoteToken": {"address": m.BOBER},
            "liquidity": {"base": 1, "quote": 1},
        },
    ]}
    with patch.object(m, "get_json", return_value=payload):
        result = m.get_onedex_woody_bober_public_quote()

    assert result["ok"] is True
    assert result["woody_amount"] == 58447
    assert result["pair_amount"] == 57006
    assert result["pair_token"] == m.BOBER
    assert "indicative" in result["reserve_source"]


def test_onedex_bober_quote_fails_closed_on_mismatched_pair():
    with patch.object(m, "get_json", return_value={"pairs": [{
        "chainId": "multiversx",
        "dexId": "onedex",
        "pairAddress": m.ONEDEX_POOL_ADDRESS + "-OTHER-000000",
        "baseToken": {"address": m.WOODY},
        "quoteToken": {"address": m.BOBER},
        "liquidity": {"base": 100, "quote": 100},
    }]}):
        result = m.get_onedex_woody_bober_public_quote()

    assert result["ok"] is False
    assert "not uniquely verified" in result["reason"]


def test_restored_bober_pool_is_active_and_included_in_lp_monitoring():
    monitor_pool = {
        "dex": "OneDex",
        "name": "WOODY/BOBER",
        "pair_address": m.ONEDEX_POOL_ADDRESS,
        "lp_token": "WOODYBOBER-1a1703",
        "quote_token": m.BOBER,
        "status": "active",
    }
    snapshot = {
        "ok": True,
        "woody_amount": 100,
        "pair_amount": 80,
        "pair_symbol": "BOBER",
        "reserve_source": "DexScreener public indexer (indicative; not on-chain verified)",
    }
    with patch.object(m, "LP_POOLS", [monitor_pool]), patch.object(
        m, "get_configured_pool_snapshot", return_value=snapshot
    ):
        rows = m._fetch_public_pool_reserves()

    assert len(rows) == 1
    assert rows[0]["pair"] == "WOODY/BOBER"
    assert rows[0]["monitorOnly"] is False
    assert "DexScreener" in rows[0]["reserveSource"]

    with patch.object(m, "LP_POOLS", [monitor_pool]), patch.object(
        m, "get_lp_holders",
        return_value={"ok": True, "lp_token_id": "WOODYBOBER-1a1703",
                      "holders": []},
    ) as get_holders:
        global_snapshot = m.build_global_snapshot()

    assert global_snapshot["pools"][0]["status_text"] == "LP token found"
    get_holders.assert_called_once_with(monitor_pool)


def test_one_dex_bober_indexer_quote_is_blocked_from_onchain_only_calculations():
    pool = {
        "dex": "OneDex",
        "name": "WOODY/BOBER",
        "pair_address": m.ONEDEX_POOL_ADDRESS,
        "lp_token": "WOODYBOBER-1a1703",
        "status": "excluded",
        "monitor_liquidity": True,
    }
    with patch.object(m, "POOL_SNAPSHOT_CACHE", {}), patch.object(
        m, "get_onedex_woody_bober_pool_snapshot",
        return_value={"ok": False, "reason": "OneDex pair view unavailable"},
    ), patch.object(m, "get_onedex_woody_bober_public_quote") as quote:
        result = m.get_configured_pool_snapshot(pool, allow_indexer_fallback=False)

    assert result["ok"] is False
    assert "not allowed" in result["reason"]
    quote.assert_not_called()


def test_liquidity_report_marks_bober_as_indexer_estimate():
    row = {
        "dex": "OneDex",
        "pair": "WOODY/BOBER",
        "woodyReserve": 100,
        "quoteReserve": 80,
        "quoteSymbol": "BOBER",
        "reserveSource": "DexScreener public indexer (indicative; not on-chain verified)",
        "monitorOnly": True,
    }
    with patch.object(m, "get_best_price", return_value={"price_usd": 0.001}), patch.object(
        m, "get_public_pool_reserves", return_value=[row]
    ):
        report = m.get_liquidity_text()

    assert "OneDex · WOODY/BOBER" in report
    assert "indexer estimate" in report



def test_onedex_bober_exact_view_checks_pair_assets_and_lp_id():
    responses = {
        "getPairFirstTokenId": m.BOBER.encode(),
        "getPairSecondTokenId": m.WOODY.encode(),
        "getPairFirstTokenReserve": (800 * 10**18).to_bytes(9, "big"),
        "getPairSecondTokenReserve": (100 * 10**18).to_bytes(9, "big"),
        "getPairLpTokenId": b"WOODYBOBER-1a1703",
    }

    def view(function, args):
        assert args == ["03b8"]
        return responses[function]

    with patch.object(m, "ONEDEX_WOODY_BOBER_PAIR_ID", 952), patch.object(
        m, "_vm_query_scalar", side_effect=view,
    ), patch.object(m, "get_token_metadata", return_value={"decimals": 18}):
        result = m.get_onedex_woody_bober_pool_snapshot()
        assert result["ok"] is True
        assert result["pair_id"] == 952
        assert result["woody_amount"] == 100
        assert result["pair_amount"] == 800
        responses["getPairLpTokenId"] = b"NOTTHELP-aaaaaa"
        assert not m.get_onedex_woody_bober_pool_snapshot()["ok"]
        responses["getPairLpTokenId"] = b"WOODYBOBER-1a1703"
        responses["getPairSecondTokenId"] = m.ONE.encode()
        assert not m.get_onedex_woody_bober_pool_snapshot()["ok"]


def test_bober_fallback_cache_is_never_used_for_onchain_only_reads():
    pool = next(p for p in m.LP_POOLS if p["lp_token"] == "WOODYBOBER-1a1703")
    exact = {"ok": True, "woody_amount": 400, "pair_amount": 800,
             "pair_token": m.BOBER, "pair_symbol": "BOBER",
             "reserve_source": "OneDex viewPair storage endpoints"}
    indexed = {**exact, "reserve_source": "DexScreener public indexer (indicative)"}
    with patch.object(m, "POOL_SNAPSHOT_CACHE", {}), patch.object(
        m, "get_onedex_woody_bober_pool_snapshot",
        side_effect=[{"ok": False}, exact],
    ) as exact_reader, patch.object(
        m, "get_onedex_woody_bober_public_quote", return_value=indexed,
    ) as quote, patch.object(m, "get_best_price", return_value={"price_usd": 0.001}):
        display = m.get_configured_pool_snapshot(pool)
        strict = m.get_configured_pool_snapshot(pool, allow_indexer_fallback=False)
        assert display["reserve_source"] == indexed["reserve_source"]
        assert strict["reserve_source"] == exact["reserve_source"]
        assert strict["pool_value_usd"] == 0.8
        assert m.get_configured_pool_snapshot(pool) == strict
        assert exact_reader.call_count == 2
        quote.assert_called_once_with()
