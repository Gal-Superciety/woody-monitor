"""Basic smoke tests to keep CI pytest step green."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import main


def test_pytest_collection_smoke() -> None:
    """Ensure at least one test is collected and executable."""
    assert True


def test_liquidity_add_is_not_sell() -> None:
    tx = {
        "txHash": "hash-liq-add",
        "function": "addLiquidity",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(1500 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1wallet",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": main.WEGLD,
                "value": str(2 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1wallet",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "LIQUIDITY_ADDED"


def test_liquidity_remove_detected() -> None:
    tx = {
        "txHash": "hash-liq-remove",
        "function": "removeLiquidity",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(1000 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1wallet",
            },
            {
                "identifier": main.WEGLD,
                "value": str(1 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1wallet",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "LIQUIDITY_REMOVED"


def test_aggregator_style_buy_is_buy_not_liquidity() -> None:
    tx = {
        "txHash": "hash-buy-agg",
        "operations": [
            {
                "identifier": main.WEGLD,
                "value": str(3 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1realwallet",
                "receiver": "erd1router",
            },
            {
                "identifier": main.WEGLD,
                "value": str(3 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1router",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": main.WOODY,
                "value": str(2200 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1realwallet",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "BUY"


def test_aggregator_style_sell_is_sell_not_liquidity() -> None:
    tx = {
        "txHash": "hash-sell-agg",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(1200 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1realwallet",
                "receiver": "erd1router",
            },
            {
                "identifier": main.WOODY,
                "value": str(1200 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1router",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": main.WEGLD,
                "value": str(1 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1realwallet",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "SELL"


def test_normal_buy_is_buy() -> None:
    tx = {
        "txHash": "hash-buy-normal",
        "operations": [
            {
                "identifier": main.WEGLD,
                "value": str(1 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1buyer",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": main.WOODY,
                "value": str(700 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1buyer",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "BUY"


def test_normal_sell_is_sell() -> None:
    tx = {
        "txHash": "hash-sell-normal",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(700 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1seller",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": main.WEGLD,
                "value": str(1 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1seller",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "SELL"


def test_non_woody_transaction_returns_none() -> None:
    tx = {
        "txHash": "hash-non-woody",
        "operations": [
            {
                "identifier": main.WEGLD,
                "value": str(2 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1wallet",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
            {
                "identifier": "USDC-c76f1f",
                "value": str(50 * (10 ** 6)),
                "decimals": 6,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1wallet",
            },
        ],
    }
    assert main.classify_tx(tx) is None


def test_liquidity_invalid_sides_returns_none() -> None:
    tx_add_missing_egld = {
        "txHash": "hash-liq-missing-egld",
        "function": "addLiquidity",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(900 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1wallet",
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
        ],
    }
    tx_remove_missing_woody = {
        "txHash": "hash-liq-missing-woody",
        "function": "removeLiquidity",
        "operations": [
            {
                "identifier": main.WEGLD,
                "value": str(1 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1wallet",
            },
        ],
    }
    assert main.classify_tx(tx_add_missing_egld) is None
    assert main.classify_tx(tx_remove_missing_woody) is None


def test_woody_only_transfer_is_not_classified_as_a_trade() -> None:
    tx = {
        "txHash": "hash-woody-transfer",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(150 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1alice",
                "receiver": "erd1bob",
            },
        ],
    }
    assert main.classify_tx(tx) is None


def test_same_direction_woody_and_quote_transfer_is_not_a_trade() -> None:
    tx = {
        "txHash": "hash-multi-token-wallet-transfer",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(150 * (10 ** 18)),
                "decimals": 18,
                "sender": "erd1alice",
                "receiver": "erd1bob",
            },
            {
                "identifier": "USDC-c76f1f",
                "value": str(50 * (10 ** 6)),
                "decimals": 6,
                "sender": "erd1alice",
                "receiver": "erd1bob",
            },
        ],
    }

    assert main.classify_tx(tx) is None


def test_router_routed_sell_without_quote_is_still_detected(monkeypatch) -> None:
    wallet = "erd1router_sell_wallet"
    monkeypatch.setattr(main, "ROUTER_ADDRESS", "erd1router")
    monkeypatch.setattr(main, "recover_quote_received_from_full_tx", lambda *args: ({}, wallet))
    tx = {
        "txHash": "hash-router-sell-no-quote",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(500 * (10 ** 18)),
                "decimals": 18,
                "sender": wallet,
                "receiver": main.ROUTER_ADDRESS,
            }
        ],
    }

    parsed = main.classify_tx(tx)

    assert parsed is not None
    assert parsed["type"] == "SELL"
    assert parsed["dex"] == "Router"


def test_xexchange_real_hash_style_wrap_and_swap_is_buy() -> None:
    tx = {
        "txHash": "2dd6c8911e1b4e6f74fb5336c7738ce90b2c8db8b3625e0fe02768b0185b69c4",
        "sender": "erd1buyerwalletxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "receiver": "erd1routerxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "value": str(2 * (10 ** 18)),
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(1300 * (10 ** 18)),
                "decimals": 18,
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": "erd1buyerwalletxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
            },
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None
    assert parsed["type"] == "BUY"


def test_scr_sell_quote_recovery() -> None:
    """SELL where quote token is returned via SCR operations, not main ops.

    Mirrors the failing root 487efc40... pattern: WOODY_SENT > 0 in main ops
    but WEGLD is only visible inside a smartContractResults entry's operations
    sub-list.  The new get_scr_flows() helper must recover it so classify_tx()
    returns SELL instead of NONE/UNMATCHED_FLOW.
    """
    wallet = "erd1seller_scr_test"
    tx = {
        "txHash": "487efc40a2ee324501459201aabf33d5016ee3165a01e9634277044aade5854a",
        "operations": [
            {
                "identifier": main.WOODY,
                "value": str(100_000 * (10 ** 18)),
                "decimals": 18,
                "sender": wallet,
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
            },
        ],
        "smartContractResults": [
            {
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": wallet,
                "operations": [
                    {
                        "identifier": main.WEGLD,
                        "value": str(1 * (10 ** 18)),
                        "decimals": 18,
                        "sender": main.XEXCHANGE_POOL_ADDRESS,
                        "receiver": wallet,
                    }
                ],
            }
        ],
    }
    parsed = main.classify_tx(tx)
    assert parsed is not None, "Expected SELL but got None (UNMATCHED_FLOW)"
    assert parsed["type"] == "SELL"
    assert parsed["woody_amount"] == 100_000.0
    assert parsed["quote_token"] == main.WEGLD


def test_get_scr_flows_extracts_received() -> None:
    """Unit test for get_scr_flows: received quote token from SCR operations."""
    wallet = "erd1test_wallet"
    tx = {
        "smartContractResults": [
            {
                "sender": main.XEXCHANGE_POOL_ADDRESS,
                "receiver": wallet,
                "operations": [
                    {
                        "identifier": main.WEGLD,
                        "value": str(2 * (10 ** 18)),
                        "decimals": 18,
                        "sender": main.XEXCHANGE_POOL_ADDRESS,
                        "receiver": wallet,
                    }
                ],
            }
        ]
    }
    scr_sent, scr_received = main.get_scr_flows(tx, wallet)
    assert main.WEGLD in scr_received
    assert abs(scr_received[main.WEGLD] - 2.0) < 1e-9
    assert main.WEGLD not in scr_sent


def test_get_scr_flows_extracts_sent() -> None:
    """Unit test for get_scr_flows: sent token from SCR operations."""
    wallet = "erd1test_wallet"
    tx = {
        "scResults": [
            {
                "sender": wallet,
                "receiver": main.XEXCHANGE_POOL_ADDRESS,
                "operations": [
                    {
                        "identifier": main.WOODY,
                        "value": str(500 * (10 ** 18)),
                        "decimals": 18,
                        "sender": wallet,
                        "receiver": main.XEXCHANGE_POOL_ADDRESS,
                    }
                ],
            }
        ]
    }
    scr_sent, scr_received = main.get_scr_flows(tx, wallet)
    assert main.WOODY in scr_sent
    assert abs(scr_sent[main.WOODY] - 500.0) < 1e-9
    assert main.WOODY not in scr_received

def test_lp_snapshot_days_include_1_15_and_last_day() -> None:
    assert main.is_lp_snapshot_day(datetime(2026, 6, 1, tzinfo=timezone.utc))
    assert main.is_lp_snapshot_day(datetime(2026, 6, 15, tzinfo=timezone.utc))
    assert main.is_lp_snapshot_day(datetime(2026, 6, 30, tzinfo=timezone.utc))
    assert not main.is_lp_snapshot_day(datetime(2026, 6, 14, tzinfo=timezone.utc))


def test_lp_rewards_are_proportional_to_monthly_average(monkeypatch) -> None:
    # Historical test fixture, not the real 2026-11-15 campaign start.
    monkeypatch.setenv("LP_REWARD_CAMPAIGN_START_DATE", "2026-01-01")
    snapshots = [_verified_usd_checkpoint(date, alice, bob) for date, alice, bob in
                 [("2026-06-01", 100, 300), ("2026-06-15", 300, 300),
                  ("2026-06-30", 200, 300)]]
    monkeypatch.setattr(main, "get_month_lp_usd_snapshots", lambda month_key=None: snapshots)
    result = main.calculate_monthly_lp_rewards(5, "2026-06")
    rewards = {row["wallet"]: row["reward_egld"] for row in result["rows"]}
    assert result["valuation_complete"] is True
    assert abs(rewards["erd1alice"] - 2.0) < 1e-10
    assert abs(rewards["erd1bob"] - 3.0) < 1e-10

def test_lp_holder_values_use_lp_token_decimals_and_raw_share(monkeypatch) -> None:
    monkeypatch.setattr(main, "discover_xexchange_lp_token_id", lambda: "LP-WOODYEGLD")
    monkeypatch.setattr(main, "get_lp_total_supply_raw_and_decimals", lambda token: (10_000 * (10 ** 18), 18))
    monkeypatch.setattr(main, "get_xexchange_pool_value_egld", lambda: 21.64)

    def fake_get_json(url, params=None):
        if url.endswith("/tokens/LP-WOODYEGLD/accounts"):
            return [
                {
                    "address": "erd1alice",
                    "balance": str(250 * (10 ** 18)),
                    "decimals": 0,  # account-level value must not override LP token decimals
                }
            ]
        return {}

    monkeypatch.setattr(main, "get_json", fake_get_json)

    result = main.fetch_lp_holders()

    assert result["ok"] is True
    holder = result["holders"][0]
    assert holder["lp_amount"] == 250.0
    assert abs(holder["estimated_egld"] - 0.541) < 1e-12


def test_monthly_rewards_use_only_the_final_snapshot(monkeypatch) -> None:
    # Historical test fixture, not the real 2026-11-15 campaign start.
    monkeypatch.setenv("LP_REWARD_CAMPAIGN_START_DATE", "2026-01-01")
    snapshots = [_verified_usd_checkpoint(date, alice, bob) for date, alice, bob in
                 [("2026-06-01", 100, 300), ("2026-06-15", 200, 200),
                  ("2026-06-30", 300, 100)]]
    monkeypatch.setattr(main, "get_month_lp_usd_snapshots", lambda month_key=None: snapshots)
    result = main.calculate_monthly_lp_rewards(8, "2026-06")
    rewards = {row["wallet"]: row["reward_egld"] for row in result["rows"]}
    assert len(result["snapshots"]) == 3
    assert result["reward_snapshot_date"] == "2026-06-30"
    assert result["total_month_end_usd"] == 400.0
    assert rewards["erd1alice"] == 6.0
    assert rewards["erd1bob"] == 2.0

def test_snapshot_average_egld_is_recomputed_from_pool_value(monkeypatch) -> None:
    # Legacy EGLD snapshots must never be used to manufacture historical USD values.
    snapshots = [{"date": "2026-06-01", "pool_value_egld": 21.64,
                  "total_lp_supply": 10000,
                  "holders": [{"wallet": "erd1alice", "lp_amount": 250,
                               "estimated_egld": 999999999}]}]
    monkeypatch.setattr(main, "get_month_lp_usd_snapshots", lambda month_key=None: snapshots)
    result = main.calculate_monthly_lp_averages("2026-06")
    assert result["valuation_complete"] is False
    assert result["rows"] == []

def _keyboard_labels(markup):
    return [button.text for row in markup.inline_keyboard for button in row]


def test_main_menu_links_to_lp_rewards_submenu() -> None:
    labels = _keyboard_labels(main.main_menu_keyboard())

    assert "💧 LP & Rewards" in labels


def test_public_menu_links_to_lp_rewards_submenu() -> None:
    labels = _keyboard_labels(main.public_menu_keyboard())

    assert "💧 LP & Rewards" in labels


def test_lp_rewards_submenu_contains_lp_tools() -> None:
    labels = _keyboard_labels(main.lp_menu_keyboard())

    assert "🪙 LP Holders" in labels
    assert "🏆 Leaderboard" in labels
    assert "📸 Snapshots" in labels
    assert "🎁 Rewards" in labels
    assert "📄 Export CSV" in labels


def test_lp_snapshots_text_lists_current_month_snapshots(monkeypatch) -> None:
    # Historical test fixture, not the real 2026-11-15 campaign start.
    monkeypatch.setenv("LP_REWARD_CAMPAIGN_START_DATE", "2026-01-01")
    monkeypatch.setattr(main, "current_month_key", lambda now=None: "2026-06")
    monkeypatch.setattr(main, "get_month_lp_usd_snapshots",
                        lambda month_key=None: [_verified_usd_checkpoint("2026-06-01", 100, 300)])
    text = main.get_lp_snapshots_text()
    assert "WOODY Global LP USD Snapshots" in text
    assert "Reward checkpoints: days *1, 15, 30*" in text
    assert "2026-06-01" in text
    assert "$400.00" in text

def test_lp_export_csv_contains_manual_reward_distribution(monkeypatch) -> None:
    monkeypatch.setattr(main, "current_month_key", lambda now=None: "2026-06")
    monkeypatch.setattr(main, "calculate_monthly_lp_rewards",
                        lambda reward_pool_egld, month_key=None: {"valuation_complete": True, "rows": [
                            {"wallet": "erd1alice", "month_end_usd": 200,
                             "share_pct": 40, "reward_egld": 2},
                            {"wallet": "erd1bob", "month_end_usd": 300,
                             "share_pct": 60, "reward_egld": 3}]})
    content, filename = main.build_lp_export_csv(5)
    csv_text = content.decode("utf-8")
    assert filename == "woody_lp_rewards_2026-06.csv"
    assert "wallet_address,month_end_value_usd,percent_of_total,reward_egld" in csv_text
    assert "erd1alice,200.00000000,40.00000000,2.000000000000000000" in csv_text
    assert "erd1bob,300.00000000,60.00000000,3.000000000000000000" in csv_text

def test_manual_lp_snapshot_can_save_same_day_and_includes_holder_percent(monkeypatch, tmp_path) -> None:
    snapshot_file = tmp_path / "lp_snapshots.json"
    monkeypatch.setattr(main, "LP_SNAPSHOT_FILE", str(snapshot_file))
    monkeypatch.setattr(
        main,
        "fetch_lp_holders",
        lambda: {
            "ok": True,
            "lp_token_id": "LP-WOODYEGLD",
            "total_supply": 100,
            "pool_value_egld": 50,
            "holders": [
                {"wallet": "erd1alice", "lp_amount": 25, "estimated_egld": 12.5},
                {"wallet": "erd1bob", "lp_amount": 75, "estimated_egld": 37.5},
            ],
        },
    )
    dt = datetime(2026, 6, 6, 12, 34, tzinfo=timezone.utc)

    first = main.save_lp_snapshot(force=True, snapshot_time=dt)
    second = main.save_lp_snapshot(force=True, snapshot_time=dt)

    assert first["ok"] is True
    assert second["ok"] is True
    assert first["snapshot"]["created_at"] == "2026-06-06T12:34:00+00:00"
    assert first["snapshot"]["holders"][0]["percent_of_total_lp"] == 25.0
    assert first["snapshot"]["holders"][1]["percent_of_total_lp"] == 75.0
    assert len(main.load_lp_snapshots()["snapshots"]) == 2


def test_lp_snapshot_confirmation_uses_requested_summary_format() -> None:
    text = main.format_lp_snapshot_confirmation(
        {
            "created_at": "2026-06-06T12:34:00+00:00",
            "pool_value_egld": 42,
            "holders": [{"wallet": "erd1alice"}, {"wallet": "erd1bob"}],
        }
    )

    assert "📸 LP Snapshot saved successfully" in text
    assert "Pool: WOODY/EGLD xExchange" in text
    assert "LP holders: 2" in text
    assert "Total LP value: 42.000000 EGLD" in text
    assert "Date: 06.06.2026 12:34" in text


def test_railway_app_redirects_to_public_command_center() -> None:
    import asyncio

    response = asyncio.run(main.woody_app_handler(None))
    assert response.status == 302
    assert response.headers["Location"] == main.WOODY_APP_URL


def test_public_status_missing_file_returns_fast_unavailable(monkeypatch, tmp_path) -> None:
    import asyncio

    monkeypatch.setattr(main, "PUBLIC_STATUS_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(main, "build_dashboard_status_payload", lambda: (_ for _ in ()).throw(AssertionError("must not query chain")))
    response = asyncio.run(main.status_json_handler(None))
    assert response.status == 503
    assert b"status_initializing" in response.body


def test_lp_supply_exact_raw_units_reconcile_against_holder_balances(monkeypatch) -> None:
    monkeypatch.setattr(main, "discover_xexchange_lp_token_id", lambda: "LP-WOODYEGLD")
    monkeypatch.setattr(main, "get_lp_total_supply_raw_and_decimals", lambda token: (10_000 * (10 ** 18), 18))
    monkeypatch.setattr(main, "get_xexchange_pool_value_egld", lambda: 21.64)

    def fake_get_json(url, params=None):
        if url.endswith("/tokens/LP-WOODYEGLD/accounts"):
            return [
                {"address": "erd1alice", "balance": str(250 * (10 ** 18))},
                {"address": "erd1bob", "balance": str(9_750 * (10 ** 18))},
            ]
        return {}

    monkeypatch.setattr(main, "get_json", fake_get_json)

    result = main.fetch_lp_holders()

    assert result["ok"] is True
    values = {h["wallet"]: h["estimated_egld"] for h in result["holders"]}
    assert abs(values["erd1alice"] - 0.541) < 1e-12
    assert abs(sum(values.values()) - 21.64) < 1e-12


def test_lp_reports_use_short_wallets_and_fixed_decimals(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_egld_usd", lambda: 3.01)
    text = main.format_snapshot_report(
        {
            "pools": [{"ok": True, "status_text": "LP token found"}],
            "total_eligible_egld": 21.64,
            "eligible_wallets": 1,
            "rows": [
                {
                    "wallet": "erd15zjkqzf54xhl5sd5dvshjwh43fe5ztvnapsjuvvsm3xuvqvtzlvqcph7yz",
                    "total_lp": 5.4986123,
                    "total_egld": 21.66123,
                    "share_pct": 97.191,
                }
            ],
        }
    )

    assert "erd15zjk...ph7yz" in text
    assert "5.4986" in text
    assert "21.6612 EGLD" in text
    assert "$65.20" in text
    assert "97.19%" in text


def test_known_woody_lp_tokens_are_detected_as_lp_tokens() -> None:
    expected = {
        "WOODYWEGLD-9832b2",
        "WOODYBOBER-1a1703",
        "WOODYONE-826f23",
        "WOODYUSDC-56b519",
        "WOODYWEGLD-5c3558",
        "WOODYMEX-12e1aa",
    }
    assert expected.issubset(main.LP_TOKEN_IDS)
    for token in expected:
        assert main.is_lp_token(token)


def test_liquidity_detection_uses_known_lp_token_without_lp_symbol() -> None:
    wallet = "erd1userwallet0000000000000000000000000000000000000000000000000"
    pool = main.ONEDEX_POOL_ADDRESS
    tx = {
        "txHash": "lp-add-onedex",
        "sender": wallet,
        "receiver": pool,
        "function": "addLiquidity",
        "operations": [
            {"identifier": main.WOODY, "value": str(100 * 10**18), "decimals": 18, "sender": wallet, "receiver": pool},
            {"identifier": "WOODYWEGLD-9832b2", "value": str(10 * 10**18), "decimals": 18, "sender": pool, "receiver": wallet},
            {"identifier": main.WEGLD, "value": str(1 * 10**18), "decimals": 18, "sender": wallet, "receiver": pool},
        ],
    }

    parsed = main.classify_tx(tx)

    assert parsed is not None
    assert parsed["type"] == "LIQUIDITY_ADDED"
    assert parsed["dex"] == "OneDex"
    assert parsed["quote_token"] == main.WEGLD
    assert parsed["quote_amount"] == 1


def test_ecompass_market_stats_extracts_cross_dex_liquidity(monkeypatch) -> None:
    class Response:
        text = '<div class="label">Liquidity</div><div class="value usd-value">$ 1,239</div><span class="label">Total TVL</span><span class="price"> $2,482</span><div class="label">Market Cap</div><div class="value usd-value">$ 3,869</div>'
        def raise_for_status(self):
            return None

    monkeypatch.setattr(main.requests, "get", lambda *args, **kwargs: Response())
    stats = main.get_ecompass_market_stats()
    assert stats["liquidity_usd"] == 1239
    assert stats["total_tvl_usd"] == 2482
    assert stats["market_cap_usd"] == 3869


def test_token_market_stats_prefers_cross_dex_liquidity(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_json", lambda url: {"accounts": 337, "price": 0.000039, "totalLiquidity": 300, "totalVolume24h": 4.48})
    monkeypatch.setattr(main, "get_ecompass_market_stats", lambda: {"liquidity_usd": 1239, "total_tvl_usd": 2482, "market_cap_usd": 3869, "source": "e-Compass cross-DEX"})
    stats = main.get_token_market_stats()
    assert stats["holders"] == 337
    assert stats["liquidity_usd"] == 1239
    assert stats["total_tvl_usd"] == 2482
    assert stats["volume_24h_usd"] == 4.48


def test_public_liquidity_total_uses_readable_pools_not_token_api(monkeypatch) -> None:
    monkeypatch.setattr(main, "build_ai_recommendation", lambda: {"price_usd": 0.00004, "recommendation": "WATCH", "confidence": 30, "risk": "LOW", "reason": "test"})
    monkeypatch.setattr(main, "get_token_market_stats", lambda: {"liquidity_usd": 307.87, "holders": 338, "volume_24h_usd": 99})
    monkeypatch.setattr(main, "VOLUME_HISTORY", [{"ts": main.time.time(), "usd": 3, "type": "BUY"}])
    monkeypatch.setattr(main, "build_market_pulse", lambda: {})
    monkeypatch.setattr(main, "build_risk_radar", lambda: {})
    monkeypatch.setattr(main, "get_accumulation_detection_payload", lambda: {})
    monkeypatch.setattr(main, "get_fake_pump_detection_payload", lambda: {})
    monkeypatch.setattr(main, "get_public_pool_reserves", lambda: [
        {"woodyReserve": 10_000_000, "quoteReserve": 100},
        {"woodyReserve": 2_000_000, "quoteReserve": 20},
        {"status": "unavailable"},
    ])
    payload = main.build_dashboard_status_payload()
    assert abs(payload["liquidity"]["totalUsd"] - 960) < 0.000001
    assert payload["liquidity"]["estimatedPoolCount"] == 2
    assert "estimated" in payload["liquidity"]["valuation"]
    assert payload["volume24hUsd"] == 3
    assert payload["volume"]["reportedApiUsd"] == 99
    assert payload["volume"]["tradeCount"] == 1


def test_reward_pool_save_reports_storage_failure(monkeypatch) -> None:
    monkeypatch.setattr(main, "read_json_file", lambda *args: {})
    monkeypatch.setattr(main, "write_json_file", lambda *args: False)
    assert main.save_last_lp_reward_pool(1.5) is False



def test_onedex_woody_pair_uses_pair_specific_view_reserves(monkeypatch) -> None:
    import base64

    values = {
        "getPairFirstTokenId": main.WOODY.encode(),
        "getPairSecondTokenId": main.WEGLD.encode(),
        "getPairFirstTokenReserve": int(12_345_678 * 10**18).to_bytes(32, "big").lstrip(b"\x00"),
        "getPairSecondTokenReserve": int(123 * 10**18).to_bytes(32, "big").lstrip(b"\x00"),
        "getPairLpTokenId": b"WOODYWEGLD-9832b2",
    }

    def fake_post_json(url, payload):
        assert url.endswith("/query")
        assert payload["args"] == ["022f"]  # pair id 559
        raw = values[payload["funcName"]]
        return {"data": {"data": {"returnData": [base64.b64encode(raw).decode()]}}}

    monkeypatch.setattr(main, "post_json", fake_post_json)
    monkeypatch.setattr(main, "get_token_metadata", lambda token: {"decimals": 18})

    snap = main.get_onedex_woody_pool_snapshot()
    assert snap["ok"] is True
    assert snap["pair_id"] == 559
    assert snap["lp_token"] == "WOODYWEGLD-9832b2"
    assert snap["woody_amount"] == 12_345_678
    assert snap["pair_symbol"] == "WEGLD"
    assert snap["pair_amount"] == 123


def test_onedex_pair_fails_closed_on_wrong_tokens(monkeypatch) -> None:
    import base64

    def fake_post_json(url, payload):
        raw_by_function = {
            "getPairFirstTokenId": b"NOTWOODY-aaaaaa",
            "getPairSecondTokenId": main.WEGLD.encode(),
            "getPairFirstTokenReserve": (1).to_bytes(1, "big"),
            "getPairSecondTokenReserve": (1).to_bytes(1, "big"),
            "getPairLpTokenId": b"WOODYWEGLD-9832b2",
        }
        raw = raw_by_function[payload["funcName"]]
        return {"data": {"data": {"returnData": [base64.b64encode(raw).decode()]}}}

    monkeypatch.setattr(main, "post_json", fake_post_json)
    snap = main.get_onedex_woody_pool_snapshot()
    assert snap["ok"] is False
    assert "verification failed" in snap["reason"]


def test_onedex_pool_snapshot_never_reads_shared_account_balances(monkeypatch) -> None:
    main.POOL_SNAPSHOT_CACHE.clear()
    monkeypatch.setattr(main, "get_json", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("shared contract balance read")))
    monkeypatch.setattr(main, "get_onedex_woody_pool_snapshot", lambda: {
        "ok": True, "woody_amount": 100, "pair_amount": 2,
        "pair_token": main.WEGLD, "pair_symbol": "WEGLD",
    })
    monkeypatch.setattr(main, "get_egld_usd", lambda: 10)
    snap = main.get_pool_snapshot(main.ONEDEX_POOL_ADDRESS, "OneDex")
    assert snap["pool_value_usd"] == 40
    assert main.get_pool_tvl_egld(main.LP_POOLS[0])["pool_value_egld"] == 4
    main.POOL_SNAPSHOT_CACHE.clear()


def test_lp_snapshot_refuses_incomplete_holder_pagination(monkeypatch) -> None:
    monkeypatch.setattr(main, "LP_HOLDERS_PAGE_SIZE", 1)
    monkeypatch.setattr(main, "discover_xexchange_lp_token_id", lambda: "LP-WOODYEGLD")
    monkeypatch.setattr(main, "get_lp_total_supply_raw_and_decimals", lambda token: (100, 0))
    monkeypatch.setattr(main, "get_xexchange_pool_value_egld", lambda: 2)
    monkeypatch.setattr(main, "get_json", lambda *args, **kwargs: [{"address": "erd1alice", "balance": "50"}])
    result = main.fetch_lp_holders(limit_pages=1)
    assert result["ok"] is False
    assert "pagination limit" in result["reason"]


def test_vm_query_uses_gateway_when_api_returns_no_values(monkeypatch) -> None:
    import base64

    urls = []

    def fake_post(url, payload):
        urls.append(url)
        if "gateway" not in url:
            return {"data": {"data": {"returnCode": "error", "returnData": []}}}
        return {"data": {"data": {"returnCode": "ok", "returnData": [base64.b64encode(b"WOODY-5f9d9c").decode()]}}}

    monkeypatch.setattr(main, "post_json", fake_post)
    assert main._vm_query_scalar("getPairFirstTokenId", ["022f"]) == b"WOODY-5f9d9c"
    assert len(urls) == 2


def test_global_rewards_refuse_partial_active_pool_snapshot(monkeypatch) -> None:
    import pytest
    partial = {"date": "2026-06-01", "valuation_complete": False,
               "pools": [{"status": "unverified", "label": "OneDex WOODY/WEGLD"}],
               "holders": [{"wallet": "erd1alice", "estimated_usd": 20}],
               "total_eligible_usd": 20}
    monkeypatch.setattr(main, "get_month_lp_usd_snapshots",
                        lambda month_key=None: [partial])
    rewards = main.calculate_monthly_lp_rewards(5, "2026-06")
    assert rewards["rows"] == []
    assert rewards["valuation_complete"] is False
    assert "No reward allocations available" in main.get_lp_rewards_text(5)
    with pytest.raises(ValueError, match="reward export withheld"):
        main.build_lp_export_csv(5)

def test_restored_onedex_bober_pool_is_reward_eligible() -> None:
    bober = next(pool for pool in main.LP_POOLS if pool.get("lp_token") == "WOODYBOBER-1a1703")
    assert bober["status"] == "active"
    assert bober["quote_token"] == main.BOBER

def test_websocket_subscriptions_stay_within_server_limit() -> None:
    import asyncio

    class Socket:
        def __init__(self):
            self.payloads = []

        async def emit(self, event, payload):
            assert event == "subscribeCustomTransfers"
            self.payloads.append(payload)

    socket = Socket()
    asyncio.run(main._send_subscriptions(socket))
    assert len(socket.payloads) <= 10
    assert {"token": main.WOODY} in socket.payloads
    assert {"address": main.ONEDEX_POOL_ADDRESS} in socket.payloads
    assert all(payload.get("token") not in main.LP_TOKEN_IDS for payload in socket.payloads)

def test_runtime_state_uses_configured_data_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(main, "DATA_DIR", str(tmp_path / "runtime"))
    main.write_json_file("data/last_alerts.json", {"BUY": {"amount": 1}})
    assert (tmp_path / "runtime" / "last_alerts.json").exists()
    assert main.read_json_file("data/last_alerts.json", {}) == {"BUY": {"amount": 1}}


def test_lp_snapshot_does_not_report_success_when_storage_fails(monkeypatch) -> None:
    monkeypatch.setattr(main, "load_lp_snapshots", lambda: {"snapshots": []})
    monkeypatch.setattr(main, "fetch_lp_holders", lambda: {
        "ok": True, "lp_token_id": "LP-WOODYEGLD", "total_supply": 100,
        "pool_value_egld": 5, "holders": [],
    })
    monkeypatch.setattr(main, "write_json_file", lambda path, payload: False)
    result = main.save_lp_snapshot(force=True)
    assert result["ok"] is False
    assert "could not be saved" in result["reason"]


def test_signal_text_and_dashboard_use_same_builders(monkeypatch) -> None:
    monkeypatch.setattr(main, "build_market_pulse", lambda hours=24: {
        "score": 42, "mood": "Defensive", "activity": "Low", "trendStrength": "Weak", "reasons": ["test flow"]})
    monkeypatch.setattr(main, "build_risk_radar", lambda hours=24: {
        "score": 38, "level": "MEDIUM", "detected": ["partial liquidity visibility"]})
    assert "Pulse Score: *42/100*" in main.get_market_pulse_text()
    assert "Mood: *Defensive*" in main.get_market_pulse_text()
    assert "Risk Score: *38/100*" in main.get_risk_radar_text()
    assert "partial liquidity visibility" in main.get_risk_radar_text()


def test_bot_liquidity_uses_same_public_pool_valuation(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_best_price", lambda: {"price_usd": 0.00004})
    pools = [
        {"dex": "OneDex", "pair": "WOODY/WEGLD", "woodyReserve": 10_000_000, "quoteReserve": 100},
        {"dex": "JEX", "pair": "WOODY/JEX", "woodyReserve": 2_000_000, "quoteReserve": 20},
        {"dex": "xExchange", "pair": "WOODY/USDC", "status": "unavailable"},
    ]
    monkeypatch.setattr(main, "get_public_pool_reserves", lambda: pools)
    payload = main.build_public_liquidity(0.00004, pools)
    assert abs(payload["totalUsd"] - 960) < 1e-8
    assert sum(pool["estimatedUsd"] or 0 for pool in payload["pools"]) == payload["totalUsd"]
    assert "*$960.00*" in main.get_liquidity_text()
    assert "unavailable" in main.get_liquidity_text()
    assert main.build_public_liquidity(0, pools)["totalUsd"] is None

def _verified_usd_checkpoint(date, alice_usd, bob_usd):
    return {"date": date, "valuation_complete": True,
            "total_eligible_usd": alice_usd + bob_usd,
            "pools": [{"label": label, "lp_token_id": token, "status": "verified"} for label, token in main.REWARD_LP_POOLS.items()],
            "holders": [{"wallet": "erd1alice", "estimated_usd": alice_usd},
                        {"wallet": "erd1bob", "estimated_usd": bob_usd}]}
