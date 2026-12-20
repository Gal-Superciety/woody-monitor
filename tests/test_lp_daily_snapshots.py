from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from core import multiversx as m


def valuation():
    return {"valuation_complete": True, "total_eligible_usd": 200,
            "holders": [{"wallet": "erd1fixture", "estimated_usd": 200}],
            "pools": [{"label": label, "lp_token_id": token, "status": "verified"}
                      for label, token in m.REWARD_LP_POOLS.items()]}


def test_daily_snapshot_saved_once_in_separate_history(tmp_path):
    instant = datetime(2026, 12, 20, 22, 10, tzinfo=timezone.utc)
    with patch.object(m, "data_path", side_effect=lambda path: str(tmp_path / Path(path).name)), \
         patch.object(m, "datetime") as clock, \
         patch.object(m, "build_global_usd_valuation", side_effect=valuation) as provider:
        clock.now.return_value = instant
        assert m.save_daily_lp_snapshot()["date"] == "2026-12-20"
        clock.now.return_value = instant.replace(minute=45)
        assert m.save_daily_lp_snapshot()["skipped"]
        assert provider.call_count == 1
        assert "6/6 pools" in m.get_daily_lp_snapshots_text()
        assert "Tracking only" in m.get_daily_lp_snapshots_text()
    assert (tmp_path / "lp_daily_usd_snapshots.json").is_file()
    assert not (tmp_path / "lp_usd_snapshots.json").exists()


def test_daily_partial_capture_retries_without_persisting_5_of_6(tmp_path):
    instant = datetime(2026, 7, 9, 21, 10, tzinfo=timezone.utc)
    incomplete = valuation()
    incomplete["pools"].pop()
    with patch.object(m, "data_path", side_effect=lambda path: str(tmp_path / Path(path).name)), \
         patch.object(m, "datetime") as clock, \
         patch.object(m, "build_global_usd_valuation", side_effect=[incomplete, valuation()]):
        clock.now.return_value = instant
        blocked = m.save_daily_lp_snapshot()
        assert not blocked["ok"] and len(blocked["missing_pools"]) == 1
        assert not (tmp_path / "lp_daily_usd_snapshots.json").exists()
        clock.now.return_value = instant.replace(minute=45)
        assert m.save_daily_lp_snapshot()["ok"]


def test_late_arrival_is_not_backdated_or_rebuilt(tmp_path):
    start = datetime(2026, 12, 20, 22, 59, tzinfo=timezone.utc)
    end = datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)
    with patch.object(m, "data_path", side_effect=lambda path: str(tmp_path / Path(path).name)), \
         patch.object(m, "datetime") as clock, \
         patch.object(m, "build_global_usd_valuation", return_value=valuation()) as provider:
        clock.now.side_effect = [start, end, end]
        assert not m.save_daily_lp_snapshot()["ok"]
        assert m.save_daily_lp_snapshot()["skipped"]
        assert provider.call_count == 1
    assert not (tmp_path / "lp_daily_usd_snapshots.json").exists()


def test_malformed_daily_store_is_never_overwritten(tmp_path):
    path = tmp_path / "lp_daily_usd_snapshots.json"
    path.write_text("{", encoding="utf-8")
    with patch.object(m, "data_path", return_value=str(path)), \
         patch.object(m, "datetime") as clock, \
         patch.object(m, "build_global_usd_valuation") as provider:
        clock.now.return_value = datetime(2026, 12, 20, 22, 10, tzinfo=timezone.utc)
        assert not m.save_daily_lp_snapshot()["ok"]
        provider.assert_not_called()
    assert path.read_text() == "{"


def test_daily_rows_never_count_as_reward_checkpoints():
    official = [dict(valuation(), date=f"2026-12-{day}") for day in ("01", "15")]
    daily = dict(valuation(), date="2026-12-31", snapshot_kind="daily_tracking")
    with patch.object(m, "get_month_lp_usd_snapshots", return_value=[*official, daily]):
        report = m.calculate_monthly_lp_rewards(5, "2026-12")
    assert report["rows"] == [] and report["missing_dates"] == ["2026-12-31"]


def test_daily_job_uses_two_berlin_local_slots_with_grace():
    queue = Mock()
    m.register_daily_lp_snapshots(queue)
    jobs = queue.run_daily.call_args_list
    assert [(j.kwargs["time"].hour, j.kwargs["time"].minute) for j in jobs] == [(23, 10), (23, 45)]
    assert all(j.kwargs["time"].tzinfo.key == "Europe/Berlin" for j in jobs)
    assert all(j.kwargs["job_kwargs"]["misfire_grace_time"] == 120 for j in jobs)
