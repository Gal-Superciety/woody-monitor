"""Persistent WOODY competition index. All amounts are integer token base units."""
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
ANCHOR = date(2026, 11, 30)
PAGE = 100
logger = logging.getLogger(__name__)
_last_logged_hour = None


def bounds(now, mode, previous=False):
    day = datetime.fromtimestamp(now, BERLIN).date()
    if mode == "14d":
        start = day - timedelta(days=(day - ANCHOR).days % 14 + 14 * previous)
        end = start + timedelta(days=14)
    else:
        start = day.replace(day=1)
        if previous:
            start = (start - timedelta(days=1)).replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
    return tuple(int(datetime.combine(d, time.min, BERLIN).timestamp()) for d in (start, end))


def database(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.execute("CREATE TABLE IF NOT EXISTS trades (root TEXT PRIMARY KEY, ts INTEGER, wallet TEXT, units TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS trades_period ON trades(ts)")
    db.execute("CREATE TABLE IF NOT EXISTS coverage (id INTEGER PRIMARY KEY, start INTEGER, until INTEGER)")
    return db


def trader_delta(tx, token, venues, real_wallet):
    wallet = tx.get("sender")
    if tx.get("status") != "success" or not wallet or not real_wallet(wallet):
        return 0
    calls = [tx, *(tx.get("results") or [])]
    def endpoint(call):
        return (call.get("function") or "").lower()
    if any(any(k in endpoint(c) for k in ("liquidity", "stake", "farm")) for c in calls):
        return 0
    if not any("swap" in endpoint(c) and c.get("receiver") in venues for c in calls):
        return 0
    delta = 0
    for op in tx.get("operations") or []:
        if op.get("identifier") == token and op.get("action") == "transfer":
            direction = int(op.get("receiver") == wallet) - int(op.get("sender") == wallet)
            delta += direction * int(op["value"])
    return delta


def sync(path, now, fetch_page, fetch_tx, delta):
    """Advance one immutable time slice only after every page and root succeeds."""
    with closing(database(path)) as db:
        initial = min(bounds(now, mode)[0] for mode in ("month", "14d"))
        with db:
            db.execute("INSERT OR IGNORE INTO coverage VALUES (1, ?, ?)", (initial, initial))
        start = db.execute("SELECT until FROM coverage").fetchone()[0]
        end = min(start + 21600, now - 300)
        if end <= start:
            return
        roots = set()
        offset = 0
        while True:
            rows = fetch_page(start, end, offset)
            if not isinstance(rows, list):
                raise ValueError("WOODY transfer page unavailable")
            for row in rows:
                root = row.get("originalTxHash") or row["txHash"]
                if start <= int(row["timestamp"]) < end:
                    roots.add(root)
            if len(rows) < PAGE:
                break
            offset += PAGE
        trades = []
        for root in sorted(roots):
            tx = fetch_tx(root)
            if not tx or tx.get("txHash") != root or tx.get("status") not in {"success", "fail", "invalid"}:
                raise ValueError(f"Unresolved WOODY transaction {root}")
            amount = delta(tx)
            if amount:
                trades.append((root, int(tx["timestamp"]), tx["sender"], str(amount)))
        with db:
            db.executemany("INSERT OR IGNORE INTO trades VALUES (?,?,?,?)", trades)
            db.execute("UPDATE coverage SET until=max(until, ?) WHERE id=1", (end,))

    # Emit the persisted standings once on startup and once per hour for operator checks.
    global _last_logged_hour
    hour = now // 3600
    if hour != _last_logged_hour:
        standings = report(path, now, "14d", False)
        logger.info("WOODY trader standings | indexed_until=%s | %s", end,
                    " | ".join(standings.splitlines()))
        _last_logged_hour = hour


def _rapid_reversal_counts(rows):
    """Count non-overlapping adjacent reverse swaps, not intent or misconduct."""
    last = {}
    counts = {}
    for wallet, ts, units in rows:
        amount = int(units)
        previous = last.get(wallet)
        if previous:
            prev_ts, prev_amount = previous
            if (ts - prev_ts <= 300 and amount * prev_amount < 0
                    and min(abs(amount), abs(prev_amount)) * 100
                    >= max(abs(amount), abs(prev_amount)) * 90):
                counts[wallet] = counts.get(wallet, 0) + 1
                last.pop(wallet)
                continue
        last[wallet] = (ts, amount)
    return counts


def report(path, now, mode, previous, *, review=False):
    start, end = bounds(now, mode, previous)
    def date_text(ts):
        return datetime.fromtimestamp(ts, BERLIN).strftime("%d.%m.%Y")
    lines = [f"🏆 WOODY Top 5 · {date_text(start)} – {date_text(end-1)} (Berlin)",
             "Ranked by WOODY bought + sold."]
    with closing(database(path)) as db:
        coverage = db.execute("SELECT start, until FROM coverage").fetchone()
        if not coverage or coverage[1] <= start or coverage[0] >= end:
            return "\n".join(lines + ["No indexed data for this period yet."])
        until = min(end, coverage[1])
        if coverage[0] > start or until < end:
            since = datetime.fromtimestamp(max(start, coverage[0]), BERLIN)
            through = datetime.fromtimestamp(until, BERLIN)
            lines.append(f"Provisional · indexed {since:%d.%m %H:%M} – {through:%d.%m %H:%M}")
        else:
            lines.append("Closed period · indexing complete.")
        totals = {}
        for wallet, amount in db.execute("SELECT wallet, units FROM trades WHERE ts>=? AND ts<?",
                                          (max(start, coverage[0]), until)):
            volume, count = totals.get(wallet, (0, 0))
            totals[wallet] = (volume + abs(int(amount)), count + 1)
        if review:
            reversals = _rapid_reversal_counts(db.execute(
                "SELECT wallet, ts, units FROM trades WHERE ts>=? AND ts<? ORDER BY ts, root",
                (max(start, coverage[0]), until),
            ))
        else:
            reversals = {}
    for rank, (wallet, (volume, count)) in enumerate(sorted(totals.items(),
            key=lambda row: (-row[1][0], row[0]))[:5], 1):
        whole, frac = divmod(volume, 10**18)
        amount = f"{whole:,}.{frac:018d}".rstrip("0").rstrip(".")
        lines.extend([f"{rank}. {amount} WOODY · {count} swaps", wallet])
        if reversals.get(wallet, 0) >= 3:
            lines.append(f"Manual review: {reversals[wallet]} rapid opposite-direction pairs.")
    if review:
        lines.append("Review flags only; ranking and reward eligibility are unchanged.")
    if not totals:
        lines.append("No qualifying swaps in the indexed interval.")
    return "\n".join(lines)
