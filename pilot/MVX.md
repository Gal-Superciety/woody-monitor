# xExchange read-only pilot

Run from the repository root with Python 3.10+ and a private persistent directory outside the checkout.

```bash
python pilot/mvx_snapshot.py WOODY WOODY-5f9d9c WOODYWEGLD-5c3558 WOODYMEX-12e1aa WOODYUSDC-56b519 --folder /data/pilot
```

For daily collection schedule this command separately at 21:00 UTC (cron 0 21 * * * on a UTC scheduler). Alert on nonzero exit. Existing daily files are never replaced. Use a distinct project key for each campaign. No schedule is installed by this script.

Use the LP identifiers as pools in lp_manager.py. Combine daily files with one header for longer periods. Review exclusions, contracts, locked positions and valuation before simulations. Only direct balances are included. API data is indexed and potentially cached, without a common pinned block. Each position is rounded down to microdollars. Balances below that precision receive zero weight. No automatic transfers or bot changes.
