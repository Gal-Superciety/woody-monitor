"""Identity guard for the six active WOODY community reward pools."""

REWARD_LP_POOLS = {
    "OneDex WOODY/WEGLD": "WOODYWEGLD-9832b2",
    "OneDex WOODY/BOBER": "WOODYBOBER-1a1703",
    "OneDex WOODY/ONE": "WOODYONE-826f23",
    "xExchange WOODY/USDC": "WOODYUSDC-56b519",
    "xExchange WOODY/EGLD": "WOODYWEGLD-5c3558",
    "xExchange WOODY/MEX": "WOODYMEX-12e1aa",
}


def reward_pool_coverage(pools, *, require_token_ids=False):
    """Match exact pair labels and, when present, their LP token identifiers.

    Historical snapshots before the identity field was added are accepted only
    if all six exact labels appear once and are verified. No historical data is
    promoted from a partial set and two OneDex pairs never collapse into one.
    """
    if not isinstance(pools, list):
        return set()
    good, seen, invalid = set(), set(), set()
    for pool in pools:
        if not isinstance(pool, dict):
            continue
        label = pool.get("label")
        if not isinstance(label, str) or label not in REWARD_LP_POOLS:
            continue
        if label in seen:
            invalid.add(label)
        seen.add(label)
        token = pool.get("lp_token_id")
        if (pool.get("status") == "verified"
                and (token == REWARD_LP_POOLS[label] or (token is None and not require_token_ids))):
            good.add(label)
    return good - invalid
