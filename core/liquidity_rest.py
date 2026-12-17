"""Bounded REST discovery of direct WOODY liquidity roots; no delivery logic."""

import re
from typing import Optional, Tuple


PAGE = 20
MAX_PAGES = 3
WINDOW = 300
LAG = 90
INTERVAL = 60
MAX_ENQUEUE = 8
PENDING_LIMIT = 64
ROOT = re.compile(r"[0-9a-f]{64}")
FUNCTIONS = {"addliquidity", "removeliquidity"}

def bounds(now: int, started: int) -> Tuple[int, int]:
    end = now - LAG
    return max(started, end - WINDOW), end


def scan(fetch, start: int, end: int) -> Optional[Tuple[str, ...]]:
    """Return canonical direct LP roots only after a complete, validated window."""
    if not 0 < end - start <= WINDOW:
        return None
    roots = set()
    for page_index in range(MAX_PAGES):
        rows = fetch(start, end, page_index * PAGE)
        if not isinstance(rows, list) or len(rows) > PAGE:
            return None
        for row in rows:
            if not isinstance(row, dict):
                return None
            stamp = row.get("timestamp")
            root = row.get("originalTxHash") or row.get("txHash")
            if type(stamp) is not int or not isinstance(root, str) or not ROOT.fullmatch(root):
                return None
            if (start <= stamp < end
                    and str(row.get("function", "")).lower() in FUNCTIONS):
                roots.add(root)
        if len(rows) < PAGE:
            return tuple(sorted(roots))
    return None


def missing(roots, pending, processed, in_progress):
    """Call on the event loop, with no awaits before using the shared queue."""
    return tuple(root for root in roots
                 if root not in pending and root not in processed and root not in in_progress)
