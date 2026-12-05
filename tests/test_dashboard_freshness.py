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
    assert result.strip() == "60"


def test_dashboard_handler_matches_website_freshness_window(tmp_path):
    payload = tmp_path / "status.json"
    payload.write_text('{"updatedAt": 1000}', encoding="utf-8")
    with patch.object(m, "PUBLIC_STATUS_FILE", str(payload)), patch.object(m.time, "time") as now:
        for clock, stale in [(1060, False), (1120, False), (1120.1, True), (939, True)]:
            now.return_value = clock
            response = asyncio.run(m.status_json_handler(None))
            assert response.status == 200
            assert json.loads(response.text)["freshness"]["stale"] is stale
