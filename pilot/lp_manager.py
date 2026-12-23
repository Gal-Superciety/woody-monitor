"""Offline LP campaign simulator. No wallet access or transfers."""
import argparse
import csv
import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def calculate(config, rows):
    project = config["project"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+", project), "Invalid project")
    pools = set(config["pools"])
    require(pools and len(pools) == len(config["pools"]), "Invalid pool list")
    start, end = map(date.fromisoformat, (config["start"], config["end"]))
    days = (end - start).days + 1
    require(1 <= days <= 366, "Invalid campaign period")
    missing = {(str(start + timedelta(days=i)), p) for i in range(days) for p in pools}
    expected = missing.copy()
    excluded = set(config["excluded"])
    seen = set()
    points = Counter()
    final = set()
    for row in rows:
        day, pool, wallet = (row[k] for k in ("day", "pool", "wallet"))
        require(row["project"] == project and (day, pool) in expected, "Unexpected project, date or pool")
        require(re.fullmatch(r"[A-Za-z0-9_-]+", wallet), "Invalid wallet label")
        key = day, pool, wallet
        require(key not in seen, "Duplicate position")
        seen.add(key)
        missing.discard((day, pool))
        raw = row["usd_micros"]
        require(re.fullmatch(r"[0-9]+", raw), "Expected nonnegative integer USD micros")
        value = int(raw)
        if value and wallet not in excluded:
            points[wallet] += value
            if day == str(end):
                final.add(wallet)
    require(not missing, "Missing daily pool snapshots")
    require(final, "No eligible final positions")
    total = sum(points[w] for w in final)
    ranking = sorted(final, key=lambda w: (-points[w], w))
    budgets = config["reward_units"]
    require(budgets, "Missing rewards")
    allocation = {}
    for asset, budget in budgets.items():
        require(type(budget) is int and budget > 0, "Invalid reward units")
        shares = {w: divmod(points[w] * budget, total) for w in ranking}
        payout = {w: pair[0] for w, pair in shares.items()}
        remainder = budget - sum(payout.values())
        for w in sorted(ranking, key=lambda w: (-shares[w][1], w))[:remainder]:
            payout[w] += 1
        allocation[asset] = payout
    return [{"project": project, "wallet": w, "usd_micro_days": points[w],
             "reward_units": {a: amounts[w] for a, amounts in allocation.items()}}
            for w in ranking]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("positions", type=Path)
    args = parser.parse_args()
    with args.positions.open(encoding="utf-8-sig", newline="") as stream:
        result = calculate(json.loads(args.config.read_text()), csv.DictReader(stream))
    print(json.dumps(result, indent=2))
