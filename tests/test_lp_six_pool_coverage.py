from datetime import datetime, timezone
from unittest.mock import patch

from core import multiversx as m
from core.lp_coverage import REWARD_LP_POOLS, reward_pool_coverage


def snapshot_projection():
    def holders(pool, require_tvl):
        assert not require_tvl
        return {"ok": True, "lp_token_id": pool["lp_token"], "total_supply_raw": "1000",
                "holders": [{"wallet": "erd1shared", "balance_raw": "250"},
                            {"wallet": "erd1" + pool["lp_token"], "balance_raw": "250"}]}

    def reserves(pool):
        return {"ok": True, "pair_token": pool["quote_token"],
                "woody_amount": 1000, "pair_amount": 10,
                "reserve_source": "test simulated on-chain reserves"}

    with patch.object(m, "get_best_price", return_value={"price_usd": 0.01}), \
         patch.object(m, "get_egld_usd", return_value=1), \
         patch.object(m, "get_verified_quote_usd", return_value={"ok": True, "price_usd": 1, "confidence": "feed"}), \
         patch.object(m, "get_lp_holders", side_effect=holders) as reads, \
         patch.object(m, "get_configured_pool_snapshot", side_effect=reserves):
        data = m.build_global_usd_valuation()
    assert {call.args[0]["lp_token"] for call in reads.call_args_list} == set(REWARD_LP_POOLS.values())
    assert reads.call_count == 6
    return data


def test_six_distinct_lp_tokens_are_used_for_same_wallet_and_rewards():
    data = snapshot_projection()
    assert reward_pool_coverage(data["pools"], require_token_ids=True) == REWARD_LP_POOLS.keys()
    assert len(data["holders"]) == 7
    assert data["total_eligible_usd"] == 60
    assert sum(p["status"] == "excluded" for p in data["pools"]) == 3
    assert len(next(h for h in data["holders"] if h["wallet"] == "erd1shared")["pools"]) == 6
    saved = [dict(data, date=f"2026-12-{day}") for day in ("01", "15", "31")]
    with patch.object(m, "get_month_lp_usd_snapshots", return_value=saved):
        result = m.calculate_monthly_lp_rewards(12, "2026-12")
    assert result["valuation_complete"]
    assert sum(r["reward_egld"] for r in result["rows"]) == 12
    assert result["rows"][0]["reward_egld"] == 6


def test_partial_or_mislabeled_pools_never_finalize_rewards():
    data = snapshot_projection()
    expected = [p for p in data["pools"] if p["status"] == "verified"]
    invalid_sets = [
        expected[:-1], expected[:-1] + [expected[0]],
        expected[:-1] + [dict(expected[-1], lp_token_id=expected[0]["lp_token_id"])],
    ]
    for invalid in invalid_sets:
        assert not m.is_valid_global_usd_snapshot(dict(data, pools=invalid))
        dates = ["2026-12-01", "2026-12-15", "2026-12-31"]
        snapshots = [dict(data, date=d) for d in dates]
        snapshots[-1]["pools"] = invalid
        with patch.object(m, "get_month_lp_usd_snapshots", return_value=snapshots):
            assert m.calculate_monthly_lp_rewards(12, "2026-12")["rows"] == []


def test_new_checkpoint_requires_explicit_pool_ids_but_preserves_full_history():
    data = snapshot_projection()
    legacy = dict(data, pools=[{k: v for k, v in p.items() if k != "lp_token_id"} for p in data["pools"]])
    assert m.is_valid_global_usd_snapshot(legacy)
    assert not reward_pool_coverage(legacy["pools"], require_token_ids=True)
    instant = datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc)
    with patch.object(m, "datetime") as clock, \
         patch.object(m, "build_global_usd_valuation", return_value=legacy), \
         patch.object(m, "read_json_file", return_value={"snapshots": []}), \
         patch.object(m, "write_json_file") as write:
        clock.now.return_value = instant
        assert not m.save_global_usd_snapshot(snapshot_time=instant)["ok"]
    write.assert_not_called()


def test_holder_report_lists_all_six_pairs_without_summing_lp_tokens():
    source = {"pools": [{"label": label, "status": "readable", "holder_count": 1}
                        for label in REWARD_LP_POOLS],
              "holders": [{"wallet": "erd1shared", "pools": [
                  {"pool": label, "lp_amount": 10} for label in REWARD_LP_POOLS]}]}
    with patch.object(m, "build_live_lp_ownership", return_value=source):
        report = m.get_lp_holders_text()
    assert "6/6" in report
    assert all(label in report for label in REWARD_LP_POOLS)
    assert "No reward allocation" in report


def test_exact_lp_flow_labels_each_active_pool_without_guessing_shared_onedex():
    for label, token in REWARD_LP_POOLS.items():
        assert m.liquidity_pair_from_lp_flows({token: 1}) == label
    assert m.liquidity_pair_from_lp_flows({"WOODYONE-826f23": 1, "WOODYBOBER-1a1703": 1}) is None
    assert m.liquidity_pair_from_lp_flows({"LPWOODJEX-1ea32b": 1}) is None
    assert m.liquidity_pair_from_lp_flows({}) is None


def test_closed_month_csv_uses_selected_month_and_manual_budget():
    data = snapshot_projection()
    saved = [dict(data, date=f"2026-12-{day}") for day in ("01", "15", "31")]
    with patch.object(m, "get_month_lp_usd_snapshots", return_value=saved) as get_snapshots:
        content, name = m.build_lp_export_csv(12, "2026-12")
    get_snapshots.assert_called_once_with("2026-12")
    assert name == "woody_lp_rewards_2026-12.csv"
    assert "erd1shared,30.00000000,50.00000000,6.000000000000000000" in content.decode()
