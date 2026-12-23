"""Read-only xExchange pilot. Run once per desired UTC day."""
import argparse
import csv
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.request import urlopen

from lp_manager import require


def fetch(path):
    with urlopen("https://api.multiversx.com/" + path, timeout=25) as response:
        return json.load(response, parse_float=Decimal)


def positions(pair, get=fetch):
    token = pair["id"]
    path = "tokens/" + token
    meta = get(path)
    require(meta["identifier"] == token and not meta["isPaused"], token + " unavailable")
    supply = int(meta["initialMinted"]) + int(meta["minted"]) - int(meta["burnt"])
    count = int(get(path + "/accounts/count"))
    require(0 < count <= 10000 and supply > 0, token + " invalid supply or unsupported count")
    balances = {}
    for offset in range(0, count, 100):
        page = get(f"{path}/accounts?from={offset}&size=100")
        require(len(page) == min(100, count-offset), token + " incomplete page")
        for entry in page:
            wallet = entry["address"]
            amount = int(entry["balance"])
            require(re.fullmatch("erd1[a-z0-9]{58}", wallet) and wallet not in balances
                    and amount > 0, token + " invalid or duplicate position")
            balances[wallet] = amount
    require(sum(balances.values()) == supply, f"{token} balances {sum(balances.values())} vs supply {supply}")
    micros = int(Decimal(str(pair["totalValue"])) * 1000000)
    require(micros > 0, token + " missing valuation")
    return [(token, w, amount * micros // supply) for w, amount in sorted(balances.items())]


def capture(project, token, pools, folder):
    require(re.fullmatch("[A-Za-z0-9_-]+", project) and pools and len(set(pools)) == len(pools),
            "Invalid project or repeated pool")
    start = datetime.now(timezone.utc)
    pairs = {p["id"]: p for p in fetch("mex/pairs?size=1000")
             if p["id"] in pools and p.get("state") == "active" and p.get("exchange") == "xexchange"
             and token in (p.get("baseId"), p.get("quoteId"))}
    require(set(pairs) == set(pools), "Missing, inactive or unrelated pool")
    with ThreadPoolExecutor(max_workers=3) as executor:
        groups = list(executor.map(positions, pairs.values()))
    require(datetime.now(timezone.utc).date() == start.date(), "UTC day changed")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{project}-{start.date()}.csv"
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage = Path(temp) / "snapshot"
        with stage.open("w", newline="") as stream:
            out = csv.writer(stream)
            out.writerow(["project","day","pool","wallet","usd_micros"])
            for group in groups:
                for row in group:
                    out.writerow([project, start.date(), *row])
        target.hardlink_to(stage)
    print(start.isoformat(), target, {group[0][0]: len(group) for group in groups})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("token")
    parser.add_argument("pools", nargs="+")
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args()
    capture(**vars(args))
