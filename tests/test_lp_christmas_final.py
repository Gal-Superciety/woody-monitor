from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from core import multiversx as m


def valuation():
    return {"valuation_complete": True, "total_eligible_usd": 200,
            "holders": [{"wallet": "erd1fixture", "estimated_usd": 200}],
            "pools": [{"label": label, "lp_token_id": token, "status": "verified"}
                      for label, token in m.REWARD_LP_POOLS.items()]}


def test_final_registered_once_for_exact_utc_cutoff():
    queue = Mock()
    with patch.object(m, "datetime") as clock:
        clock.now.return_value = m.LP_CHRISTMAS_CUTOFF - timedelta(days=1)
        m.register_christmas_lp_final(queue)
        clock.now.return_value = m.LP_CHRISTMAS_CUTOFF + timedelta(seconds=1)
        m.register_christmas_lp_final(queue)
    assert queue.run_once.call_count == 1
    assert queue.run_once.call_args.kwargs["when"].isoformat() == "2026-12-25T19:00:00+00:00"


def test_final_persists_separately_and_is_not_resampled(tmp_path):
    with patch.object(m, "datetime") as clock, \
         patch.object(m, "data_path", side_effect=lambda path: str(tmp_path / Path(path).name)), \
         patch.object(m, "build_global_usd_valuation", return_value=valuation()) as build:
        clock.now.return_value = m.LP_CHRISTMAS_CUTOFF + timedelta(seconds=30)
        result = m.save_christmas_lp_final()
        assert result["ok"] and result["snapshot"]["scheduled_for_utc"] == "2026-12-25T19:00:00+00:00"
        clock.now.return_value += timedelta(hours=3)
        assert m.save_christmas_lp_final()["skipped"]
        assert "6/6 pools" in m.get_christmas_lp_final_text()
    assert build.call_count == 1
    assert {f.name for f in tmp_path.iterdir()} == {"lp_christmas_2026_final.json"}


def test_final_rejects_partial_and_cannot_use_regular_late_snapshot(tmp_path):
    data = valuation()
    data["pools"].pop()
    with patch.object(m, "datetime") as clock, \
         patch.object(m, "data_path", side_effect=lambda path: str(tmp_path / Path(path).name)), \
         patch.object(m, "build_global_usd_valuation", return_value=data) as build:
        for delta in (-1, 180, 11400):
            clock.now.return_value = m.LP_CHRISTMAS_CUTOFF + timedelta(seconds=delta)
            assert not m.save_christmas_lp_final()["ok"]
        build.assert_not_called()
        clock.now.return_value = m.LP_CHRISTMAS_CUTOFF
        assert len(m.save_christmas_lp_final()["missing_pools"]) == 1
    assert not list(tmp_path.iterdir())


def test_christmas_row_never_substitutes_for_the_month_end_checkpoint():
    rows = [dict(valuation(), date=f"2026-12-{day}") for day in ("01", "15")]
    rows.append(dict(valuation(), date="2026-12-31", snapshot_kind="christmas_final_tracking"))
    with patch.object(m, "get_month_lp_usd_snapshots", return_value=rows):
        result = m.calculate_monthly_lp_rewards(5, "2026-12")
    assert result["rows"] == [] and result["missing_dates"] == ["2026-12-31"]
