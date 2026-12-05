import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import multiversx as m


def test_dashboard_long_interval_is_capped():
    result = subprocess.check_output(
        [sys.executable, "-c", "from config import PUBLIC_STATUS_INTERVAL; print(PUBLIC_STATUS_INTERVAL)"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PUBLIC_STATUS_INTERVAL": "300"},
        text=True,
    )
    assert result.strip() == "30"


def test_dashboard_handler_matches_website_freshness_window(tmp_path):
    payload = tmp_path / "status.json"
    payload.write_text('{"updatedAt": 1000}', encoding="utf-8")
    with patch.object(m, "PUBLIC_STATUS_FILE", str(payload)), patch.object(m.time, "time") as now:
        for clock, stale in [(1060, False), (1120, False), (1120.1, True), (939, True)]:
            now.return_value = clock
            response = asyncio.run(m.status_json_handler(None))
            assert response.status == 200
            assert json.loads(response.text)["freshness"]["stale"] is stale



def test_dashboard_signals_share_one_active_lp_observation_per_refresh(monkeypatch):
    pool = {"status": "active", "lp_token": "fixture"}
    monkeypatch.setattr(m, "LP_POOLS", [pool])
    observed = []

    def pool_data(configured):
        observed.append(configured)
        return {"ok": True}

    def dashboard():
        for _ in range(5):
            assert m.get_active_lp_pool_snapshots() == [{"ok": True}]
        return {"ok": True}

    monkeypatch.setattr(m, "get_configured_pool_snapshot", pool_data)
    monkeypatch.setattr(m, "_build_dashboard_status_payload", dashboard)
    assert m.build_dashboard_status_payload() == {"ok": True}
    assert observed == [pool]
    assert m.build_dashboard_status_payload() == {"ok": True}
    m.get_active_lp_pool_snapshots()
    assert observed == [pool, pool, pool]
