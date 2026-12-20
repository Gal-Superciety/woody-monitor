import os
import time
import random
import re
import logging
import asyncio
import json
import threading
import tempfile
import traceback
import calendar
import csv
import math
import base64
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, time as datetime_time
from zoneinfo import ZoneInfo
from io import BytesIO, StringIO
from typing import Dict, Optional, Tuple, List, Any, Set

import requests
import socketio
from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import *
from core.x_posts_reader import XOfficialPostsReader, post_media, post_url
from core.lp_coverage import REWARD_LP_POOLS, reward_pool_coverage

# =========================================================
# LOGGING
# =========================================================
class JsonFormatter(logging.Formatter):
    """Small structured logging formatter without external dependencies."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        reserved = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__)
        extras = {key: value for key, value in record.__dict__.items() if key not in reserved and not key.startswith("_")}
        if extras:
            payload["extra"] = extras
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging() -> None:
    root_logger = logging.getLogger()
    if not any(getattr(handler.formatter, "_woody_json", False) for handler in root_logger.handlers):
        handler = logging.StreamHandler()
        formatter = JsonFormatter()
        formatter._woody_json = True  # type: ignore[attr-defined]
        handler.setFormatter(formatter)
        root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)
    # httpx logs full request URLs. Telegram Bot API embeds the bot token in
    # the URL path, so INFO-level request logging would leak credentials.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


configure_logging()
logger = logging.getLogger("WOODY_MONITOR_V2")

# =========================================================
# GLOBALS
# =========================================================
UA = {"User-Agent": "WOODY Monitor V2"}

PRICE_CACHE: Dict[str, Tuple[float, float]] = {}
BEST_PRICE_CACHE: Optional[Tuple[Dict[str, Any], float]] = None
POOL_SNAPSHOT_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
ROOT_PENDING: Dict[str, Dict[str, Any]] = {}
ROOT_PROCESSED: Set[str] = set()
ROOT_IN_PROGRESS: Set[str] = set()
PROCESS_PENDING_LOCK: Optional[asyncio.Lock] = None
WS_CONNECTED = False
WS_STOP_EVENT: Optional[asyncio.Event] = None
WS_TASK: Optional[asyncio.Task] = None
PUBLIC_HTTP_THREAD: Optional[threading.Thread] = None
LP_REWARD_SNAPSHOT_LOCK = threading.Lock()
LP_DAILY_SNAPSHOT_FILE = "data/lp_daily_usd_snapshots.json"
LP_CHRISTMAS_FINAL_FILE = "data/lp_christmas_2026_final.json"
LP_CHRISTMAS_CUTOFF = datetime(2026, 12, 25, 19, 0, tzinfo=timezone.utc)
LP_CHRISTMAS_START_GRACE = 120
API_OK_COUNT = 0
API_FAIL_COUNT = 0
LAST_API_ERROR = "N/A"
PUBLIC_POOL_RESERVES_CACHE: Optional[Tuple[List[Dict[str, Any]], float]] = None
PUBLIC_POOL_RESERVES_CACHE_LOCK = threading.Lock()
PUBLIC_POOL_RESERVES_CACHE_TTL_SECONDS = max(
    30, int(os.getenv("PUBLIC_POOL_RESERVES_CACHE_TTL_SECONDS", "60"))
)
PUBLIC_POOL_RESERVES_CACHE_REFRESHING = False
# Dashboard signals should reuse the same pool observations per build, even if
# a slow build outlives the per-pool cache. Telegram and LP jobs remain separate.
DASHBOARD_BUILD_CACHE: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "dashboard_build_cache", default=None,
)
LAST_ALERT_SENT_AT = 0
LAST_TX_PROCESSED = ""
LAST_ROOT_PROCESSED_AT = 0
LAST_WOODY_TX_AT = 0
LAST_EGLD_USD_SOURCE = "N/A"
TX_DETAILS_CACHE: Dict[str, Tuple[Optional[dict], float]] = {}
LP_TOKEN_CACHE: Optional[Tuple[str, float]] = None
TX_DETAILS_CACHE_TTL_SECONDS = int(os.getenv("TX_DETAILS_CACHE_TTL_SECONDS", "45"))
ROOT_PROCESSING_CONCURRENCY = max(1, int(os.getenv("ROOT_PROCESSING_CONCURRENCY", "4")))

LAST_HOLDERS_COUNT: Optional[int] = None
PENDING_HOLDER_VALUE: Optional[int] = None
MVX_RATE_LIMIT_LOCK = threading.Lock()
MVX_RATE_LIMIT_TOKENS = float(MVX_API_RATE_LIMIT_BURST)
MVX_RATE_LIMIT_UPDATED_AT = time.monotonic()
MVX_RATE_LIMIT_COOLDOWN_UNTIL = 0.0
MVX_RATE_LIMIT_FAILURES = 0

DATA_DIR = os.getenv("DATA_DIR", "data").strip()
LAST_ALERTS_FILE = os.getenv("LAST_ALERTS_FILE", "data/last_alerts.json").strip()
TOP_VOLUME_FILE = os.getenv("TOP_VOLUME_FILE", "data/top_volume.json").strip()
VOLUME_HISTORY_FILE = os.getenv("VOLUME_HISTORY_FILE", "data/volume_history.json").strip()
ROOT_CACHE_FILE = os.getenv("ROOT_CACHE_FILE", "data/root_cache.json").strip()
PUBLIC_STATUS_FILE = os.getenv("PUBLIC_STATUS_FILE", "public/woody-monitor-status.json").strip()
WOODY_APP_URL = os.getenv("WOODY_APP_URL", "https://woody-website.vercel.app/app").strip()
PUBLIC_STATUS_HOST = os.getenv("PUBLIC_STATUS_HOST", "0.0.0.0").strip()
PUBLIC_STATUS_PORT = int(
    os.getenv("PUBLIC_STATUS_PORT")
    or os.getenv("PORT")
    or "8080"
)

TOP_VOLUME: Dict[str, Dict[str, float]] = {}
VOLUME_HISTORY: List[Dict[str, float]] = []
LAST_ALERTS: Dict[str, Dict[str, Any]] = {"BUY": {}, "SELL": {}}
LAST_KNOWN_WOODY_USD: float = 0.0

X_POSTS_READER = XOfficialPostsReader(
    bearer_token=X_BEARER_TOKEN,
    username=X_OFFICIAL_USERNAME,
    state_file=X_POST_STATE_FILE,
    timeout_seconds=API_TIMEOUT_SECONDS,
    max_results=X_POST_MAX_RESULTS,
)

WATCHED_POOLS = {
    XEXCHANGE_POOL_ADDRESS: "xExchange",
    ONEDEX_POOL_ADDRESS: "OneDex",
    WOODY_USDC_POOL_ADDRESS: "WOODY/USDC",
    WOODY_BOBER_POOL_ADDRESS: "WOODY/BOBER",
    WOODY_JEX_POOL_ADDRESS: "WOODY/JEX",
    WOODY_MEX_POOL_ADDRESS: "WOODY/MEX",
}
WATCHED_POOLS = {k: v for k, v in WATCHED_POOLS.items() if k}
LP_TOKEN_IDS: Set[str] = {str(pool.get("lp_token") or "").strip() for pool in LP_POOLS if str(pool.get("lp_token") or "").strip()}
LP_TOKEN_LABELS: Dict[str, str] = {str(pool.get("lp_token") or "").strip(): f"{pool.get('dex', '?')} {pool.get('name', '?')}" for pool in LP_POOLS if str(pool.get("lp_token") or "").strip()}
POOL_PAIR_HINTS = {
    XEXCHANGE_POOL_ADDRESS: WEGLD,
    ONEDEX_POOL_ADDRESS: WEGLD,
    WOODY_USDC_POOL_ADDRESS: USDC_HINT,
    WOODY_BOBER_POOL_ADDRESS: BOBER,
    WOODY_JEX_POOL_ADDRESS: JEX,
    WOODY_MEX_POOL_ADDRESS: MEX,
}
for _pool in LP_POOLS:
    _addr = str(_pool.get("pair_address") or "").strip()
    _quote = str(_pool.get("quote_token") or "").strip()
    if _addr and _quote:
        POOL_PAIR_HINTS.setdefault(_addr, _quote)

MARKET_CONTEXT_TOKENS: List[Tuple[str, str]] = [
    ("EGLD", WEGLD),
    ("BOBER", BOBER),
    ("MEX", MEX),
]
if JEX:
    MARKET_CONTEXT_TOKENS.append(("JEX", JEX))
if ONE:
    MARKET_CONTEXT_TOKENS.append(("ONE", ONE))

DEFAULT_TECH_ADDRESSES = {
    XEXCHANGE_POOL_ADDRESS,
    ONEDEX_POOL_ADDRESS,
    WOODY_USDC_POOL_ADDRESS,
    WOODY_BOBER_POOL_ADDRESS,
    WOODY_JEX_POOL_ADDRESS,
    WOODY_MEX_POOL_ADDRESS,
    WOODY_OLV_POOL_ADDRESS,
    ONEDEX_BURN_ADDRESS,
    ROUTER_ADDRESS,
    "erd1qqqqqqqqqqqqqpgq5rf2sppxk2xu4m0pkmugw2es4gak3rgjah0sxvajva",
    "erd1xp9gdkln4s3t8qd2pw6sr7de6dfyy33yath48m6sc9ndt9jv08yqp84mtg",
    "erd17dr22kal8p9halkyp0xxe9kf7euyvn9j0jyr67223k8ccdtgdnuq2wfu5s",
    "erd1qqqqqqqqqqqqqpgqcc69ts8409p3h77q5chsaqz57y6hugvc4fvs64k74v",
    "erd1qqqqqqqqqqqqqpgqjsnxqprks7qxfwkcg2m2v9hxkrchgm9akp2segrswt",
}
KNOWN_TECH_ADDRESSES = {x for x in DEFAULT_TECH_ADDRESSES | EXTRA_TECHNICAL_ADDRESSES if x}
KNOWN_TECH_ADDRESSES.update({p.get("pair_address") for p in LP_POOLS if p.get("pair_address")})

# =========================================================
# HELPERS
# =========================================================
def safe_float(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value))
    except Exception:
        return default


def amount_from_raw(raw: Any, decimals: Any) -> float:
    try:
        return int(str(raw)) / (10 ** int(decimals))
    except Exception:
        return 0.0


def symbol(token_id: str) -> str:
    if not token_id:
        return "?"
    return token_id.split("-")[0]


def short_wallet(addr: str) -> str:
    if not addr:
        return "unknown"
    if len(addr) <= 16:
        return addr
    return f"{addr[:8]}...{addr[-5:]}"


def fmt_lp(value: Any) -> str:
    return f"{safe_float(value):,.4f}"


def fmt_egld(value: Any) -> str:
    return f"{safe_float(value):,.4f} EGLD"


def fmt_usd(value: Any) -> str:
    return f"${safe_float(value):,.2f}"


def fmt_pct(value: Any) -> str:
    return f"{safe_float(value):,.2f}%"


def rank_emoji(idx: int) -> str:
    return {1: "🥇", 2: "🥈", 3: "🥉"}.get(idx, f"{idx}.")


def is_technical_address(addr: str) -> bool:
    if not addr:
        return False
    if addr in KNOWN_TECH_ADDRESSES:
        return True
    if addr.startswith("erd1qqqqqqqqqqqqqpgq"):
        return True
    return False


def is_real_wallet(addr: str) -> bool:
    return bool(addr) and not addr.startswith("erd1dead") and not is_technical_address(addr)


def _asset_candidates(path: str) -> list[str]:
    if not path:
        return []
    name = str(path).strip()
    module_dir = os.path.dirname(os.path.abspath(__file__))
    project_dir = os.path.dirname(module_dir)
    # Assets may live in the project root (current repository layout) or next to this module.
    return [
        os.path.join(project_dir, name),
        os.path.join(module_dir, name),
    ]


def file_exists(path: str) -> bool:
    return any(os.path.isfile(candidate) for candidate in _asset_candidates(path))


def image_path(path: str) -> str:
    candidates = _asset_candidates(path)
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    # Keep the old behavior for diagnostics even when the asset is missing.
    return candidates[0] if candidates else str(path)


def data_path(path: str) -> str:
    if os.path.isabs(path):
        return path
    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if path == "data" or path.startswith("data/"):
        base_dir = DATA_DIR if os.path.isabs(DATA_DIR) else os.path.join(project_dir, DATA_DIR)
        return os.path.join(base_dir, path[5:] if path.startswith("data/") else "")
    return os.path.join(project_dir, path)


def ensure_data_dir() -> None:
    os.makedirs(data_path(DATA_DIR), exist_ok=True)


def read_json_file(path: str, default: Any) -> Any:
    try:
        with open(data_path(path), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_file(path: str, payload: Any) -> bool:
    temporary = ""
    try:
        target = data_path(path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".woody-", suffix=".tmp", dir=os.path.dirname(target))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(temporary, target)
        return True
    except Exception as exc:
        logger.warning("Failed writing json file %s -> %s", path, exc)
        return False
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def trim_old_volume_entries(hours: int = 24) -> None:
    global VOLUME_HISTORY
    cutoff = time.time() - (hours * 3600)
    VOLUME_HISTORY = [x for x in VOLUME_HISTORY if safe_float(x.get("ts")) >= cutoff]


def save_runtime_state() -> None:
    trim_old_volume_entries(48)
    write_json_file(LAST_ALERTS_FILE, LAST_ALERTS)
    write_json_file(TOP_VOLUME_FILE, TOP_VOLUME)
    write_json_file(VOLUME_HISTORY_FILE, VOLUME_HISTORY)
    # Keep a bounded processed-roots cache to avoid unbounded growth.
    roots = list(ROOT_PROCESSED)[-5000:]
    write_json_file(ROOT_CACHE_FILE, {"roots": roots})


def load_runtime_state() -> None:
    global LAST_ALERTS, TOP_VOLUME, VOLUME_HISTORY
    LAST_ALERTS = read_json_file(LAST_ALERTS_FILE, {"BUY": {}, "SELL": {}})
    TOP_VOLUME = read_json_file(TOP_VOLUME_FILE, {})
    VOLUME_HISTORY = read_json_file(VOLUME_HISTORY_FILE, [])

    cache = read_json_file(ROOT_CACHE_FILE, {"roots": []})
    for root in cache.get("roots", []):
        if isinstance(root, str) and root:
            ROOT_PROCESSED.add(root)




def validate_runtime_config() -> None:
    validate_config()
    if BIG_ALERT_USD < MIN_ALERT_USD:
        raise ValueError("BIG_ALERT_USD must be greater than or equal to MIN_ALERT_USD")
    if WHALE_ALERT_USD < BIG_ALERT_USD:
        raise ValueError("WHALE_ALERT_USD must be greater than or equal to BIG_ALERT_USD")
    if SUPER_WHALE_ALERT_USD < WHALE_ALERT_USD:
        raise ValueError("SUPER_WHALE_ALERT_USD must be greater than or equal to WHALE_ALERT_USD")
    if ROOT_MAX_AGE_SECONDS < ROOT_SETTLE_SECONDS:
        raise ValueError("ROOT_MAX_AGE_SECONDS must be greater than or equal to ROOT_SETTLE_SECONDS")
    if not ROUTER_ADDRESS:
        logger.warning("CONFIG WARNING | ROUTER_ADDRESS is empty; routed swap SELL detection may misidentify real wallet and miss quote recovery")
    if USE_WEBHOOKS:
        if not WEBHOOK_URL:
            raise ValueError("WEBHOOK_URL is required when USE_WEBHOOKS=true")
        if not WEBHOOK_URL.startswith(("https://", "http://")):
            raise ValueError("WEBHOOK_URL must start with http:// or https:// when USE_WEBHOOKS=true")
        if not WEBHOOK_PATH or not WEBHOOK_PATH.startswith("/"):
            raise ValueError("WEBHOOK_PATH must start with / when USE_WEBHOOKS=true")
        if not 1 <= WEBHOOK_PORT <= 65535:
            raise ValueError("WEBHOOK_PORT must be between 1 and 65535 when USE_WEBHOOKS=true")

def _is_mvx_api_url(url: str) -> bool:
    return bool(url and MVX_API and url.startswith(MVX_API.rstrip("/") + "/"))


def _register_mvx_rate_limit_backoff(retry_after: Any = None) -> float:
    """Pause all MultiversX API requests after a 429 response."""
    global MVX_RATE_LIMIT_COOLDOWN_UNTIL, MVX_RATE_LIMIT_FAILURES
    global MVX_RATE_LIMIT_TOKENS, MVX_RATE_LIMIT_UPDATED_AT
    now = time.monotonic()
    try:
        requested_delay = max(0.0, float(retry_after))
    except (TypeError, ValueError, OverflowError):
        requested_delay = 0.0

    with MVX_RATE_LIMIT_LOCK:
        MVX_RATE_LIMIT_FAILURES += 1
        fallback_delay = min(60.0, float(2 ** min(MVX_RATE_LIMIT_FAILURES, 6)))
        delay = min(120.0, max(requested_delay, fallback_delay))
        MVX_RATE_LIMIT_COOLDOWN_UNTIL = max(
            MVX_RATE_LIMIT_COOLDOWN_UNTIL, now + delay
        )
        MVX_RATE_LIMIT_TOKENS = 0.0
        MVX_RATE_LIMIT_UPDATED_AT = now
    logger.warning(
        "MVX API rate limited | cooldown_seconds=%.1f failures=%s",
        delay, MVX_RATE_LIMIT_FAILURES,
    )
    return delay


def _mark_mvx_api_success() -> None:
    global MVX_RATE_LIMIT_FAILURES
    with MVX_RATE_LIMIT_LOCK:
        MVX_RATE_LIMIT_FAILURES = 0


def _wait_for_mvx_rate_limit() -> None:
    global MVX_RATE_LIMIT_TOKENS, MVX_RATE_LIMIT_UPDATED_AT
    while True:
        with MVX_RATE_LIMIT_LOCK:
            now = time.monotonic()
            if now < MVX_RATE_LIMIT_COOLDOWN_UNTIL:
                wait_seconds = MVX_RATE_LIMIT_COOLDOWN_UNTIL - now
            else:
                elapsed = max(0.0, now - MVX_RATE_LIMIT_UPDATED_AT)
                MVX_RATE_LIMIT_TOKENS = min(
                    float(MVX_API_RATE_LIMIT_BURST),
                    MVX_RATE_LIMIT_TOKENS
                    + elapsed * float(MVX_API_RATE_LIMIT_PER_SECOND),
                )
                MVX_RATE_LIMIT_UPDATED_AT = now
                if MVX_RATE_LIMIT_TOKENS >= 1.0:
                    MVX_RATE_LIMIT_TOKENS -= 1.0
                    return
                wait_seconds = (
                    1.0 - MVX_RATE_LIMIT_TOKENS
                ) / float(MVX_API_RATE_LIMIT_PER_SECOND)
        logger.debug("MVX API rate limit wait", extra={"wait_seconds": wait_seconds})
        time.sleep(min(max(wait_seconds, 0.01), 1.0))


def _record_api_failure(exc: Exception, url: str) -> None:
    global API_FAIL_COUNT, LAST_API_ERROR
    API_FAIL_COUNT += 1
    LAST_API_ERROR = f"{type(exc).__name__}: {exc}"
    response = getattr(exc, "response", None)
    if (_is_mvx_api_url(url)
            and getattr(response, "status_code", None) == 429):
        headers = getattr(response, "headers", {}) or {}
        _register_mvx_rate_limit_backoff(headers.get("Retry-After"))


def get_json(url: str, params: Optional[dict] = None) -> Optional[Any]:
    global API_OK_COUNT
    try:
        if _is_mvx_api_url(url):
            _wait_for_mvx_rate_limit()
        logger.debug("HTTP GET", extra={"url": url, "params": params})
        r = requests.get(url, params=params, headers=UA, timeout=API_TIMEOUT_SECONDS)
        r.raise_for_status()
        payload = r.json()
        API_OK_COUNT += 1
        if _is_mvx_api_url(url):
            _mark_mvx_api_success()
        return payload
    except Exception as exc:
        _record_api_failure(exc, url)
        logger.warning("GET JSON failed for %s -> %s", url, exc)
        return None


def post_json(url: str, payload: dict) -> Optional[Any]:
    global API_OK_COUNT
    try:
        if _is_mvx_api_url(url):
            _wait_for_mvx_rate_limit()
        logger.debug("HTTP POST", extra={"url": url})
        r = requests.post(url, json=payload, headers=UA, timeout=API_TIMEOUT_SECONDS)
        r.raise_for_status()
        result = r.json()
        API_OK_COUNT += 1
        if _is_mvx_api_url(url):
            _mark_mvx_api_success()
        return result
    except Exception as exc:
        _record_api_failure(exc, url)
        logger.warning("POST JSON failed for %s -> %s", url, exc)
        return None


def get_tx_details(tx_hash: str) -> Optional[dict]:
    if not tx_hash:
        return None
    params = {
        "withOperations": "true",
        "withScResults": "true",
        "withLogs": "true",
    }
    data = get_json(f"{MVX_API}/transactions/{tx_hash}", params=params)
    return data if isinstance(data, dict) else None


def get_tx_details_cached(tx_hash: str, force_refresh: bool = False) -> Optional[dict]:
    if not tx_hash:
        return None
    now = time.time()
    cached = TX_DETAILS_CACHE.get(tx_hash)
    if cached and not force_refresh:
        cached_tx, cached_at = cached
        if now - cached_at <= TX_DETAILS_CACHE_TTL_SECONDS:
            logger.debug("TX CACHE | hit root=%s age=%.1fs", tx_hash, now - cached_at)
            return cached_tx
    tx = get_tx_details(tx_hash)
    TX_DETAILS_CACHE[tx_hash] = (tx, now)
    return tx


def chat_targets() -> List[str]:
    targets: List[str] = []
    if ENABLE_PRIVATE_ALERTS and PRIVATE_CHAT_ID:
        targets.append(PRIVATE_CHAT_ID)
    if ENABLE_GROUP_ALERTS and GROUP_CHAT_ID:
        targets.append(GROUP_CHAT_ID)
    return targets

# =========================================================
# PRICE / LIQUIDITY / HOLDERS
# =========================================================
def reserves(pair_address: str) -> Dict[str, float]:
    data = get_json(f"{MVX_API}/accounts/{pair_address}/tokens")
    if not isinstance(data, list):
        return {}
    out: Dict[str, float] = {}
    for item in data:
        token = str(item.get("identifier") or "")
        if not token:
            continue
        out[token] = amount_from_raw(item.get("balance"), item.get("decimals"))
    return out


def get_egld_usd() -> float:
    global LAST_EGLD_USD_SOURCE
    now = time.time()
    cached = PRICE_CACHE.get("egld_usd")
    if cached and cached[0] > 0 and now - cached[1] < EGLD_PRICE_SOFT_TTL_SECONDS:
        return cached[0]

    fallback_price = safe_float(cached[0]) if cached else 0.0
    fallback_age = now - cached[1] if cached else -1.0

    data = get_json(COINGECKO_EGLD_API)
    try:
        price = safe_float(data["elrond-erd-2"]["usd"])
    except Exception:
        price = 0.0

    if price > 0:
        PRICE_CACHE["egld_usd"] = (price, now)
        LAST_EGLD_USD_SOURCE = "coingecko"
        return price

    for source_name, source_url, parser in (
        ("binance", BINANCE_EGLD_PRICE_API, lambda payload: safe_float(payload.get("price")) if isinstance(payload, dict) else 0.0),
        ("coinbase", COINBASE_EGLD_SPOT_API, lambda payload: safe_float(payload.get("data", {}).get("amount")) if isinstance(payload, dict) else 0.0),
    ):
        payload = get_json(source_url)
        parsed = parser(payload)
        if parsed > 0:
            PRICE_CACHE["egld_usd"] = (parsed, now)
            LAST_EGLD_USD_SOURCE = source_name
            logger.warning(
                "PRICE_FALLBACK_USED | token=EGLD source=%s computed_usd=%.8f reason=coingecko_unavailable",
                source_name,
                parsed,
            )
            return parsed

    if fallback_price > 0 and (fallback_age < 0 or fallback_age <= EGLD_PRICE_HARD_TTL_SECONDS):
        logger.warning(
            "PRICE_FALLBACK_USED | token=EGLD source=last_known computed_usd=%.8f age_sec=%.1f reason=coingecko_unavailable",
            fallback_price,
            max(fallback_age, 0.0),
        )
        LAST_EGLD_USD_SOURCE = "last_known"
        return fallback_price

    return 0.0


def find_token_amount(res_map: Dict[str, float], token_hint: str) -> float:
    if token_hint in res_map:
        return safe_float(res_map[token_hint])

    hint = token_hint.upper()
    for token_id, amount in res_map.items():
        if hint in token_id.upper():
            return safe_float(amount)
    return 0.0


def get_best_price() -> Optional[Dict[str, Any]]:
    global BEST_PRICE_CACHE
    now = time.time()
    if BEST_PRICE_CACHE and now - BEST_PRICE_CACHE[1] < PRICE_TTL_SECONDS:
        return BEST_PRICE_CACHE[0]

    egld_usd = get_egld_usd()

    # xExchange WOODY/WEGLD
    r = reserves(XEXCHANGE_POOL_ADDRESS)
    woody = find_token_amount(r, WOODY)
    wegld = find_token_amount(r, WEGLD)
    if woody > 0 and wegld > 0:
        p_egld = wegld / woody
        best = {
            "price_egld": p_egld,
            "price_usd": p_egld * egld_usd,
            "source": "xExchange WOODY/WEGLD",
            "woody_reserve": woody,
            "quote_symbol": "WEGLD",
            "quote_reserve": wegld,
        }
        BEST_PRICE_CACHE = (best, now)
        return best

    # WOODY/USDC fallback
    r = reserves(WOODY_USDC_POOL_ADDRESS)
    woody = find_token_amount(r, WOODY)
    usdc = 0.0
    for token_id, amount in r.items():
        if USDC_HINT.upper() in token_id.upper():
            usdc = amount
            break

    if woody > 0 and usdc > 0:
        p_usd = usdc / woody
        best = {
            "price_egld": p_usd / egld_usd if egld_usd > 0 else 0.0,
            "price_usd": p_usd,
            "source": "WOODY/USDC",
            "woody_reserve": woody,
            "quote_symbol": "USDC",
            "quote_reserve": usdc,
        }
        BEST_PRICE_CACHE = (best, now)
        return best

    return None


def get_ecompass_market_stats() -> Dict[str, Any]:
    """Read the cross-DEX WOODY market summary published by e-Compass."""
    try:
        response = requests.get(ECOMPASS_TOKEN_URL, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html,application/xhtml+xml"}, timeout=API_TIMEOUT_SECONDS)
        response.raise_for_status()
        html = response.text
    except Exception as exc:
        logger.warning("ECOMPASS_MARKET_UNAVAILABLE | error=%s", exc)
        return {}

    def extract_after(label: str) -> float:
        pos = html.find(label)
        if pos < 0:
            return 0.0
        window = html[pos:pos + 500]
        match = re.search(r"\$\s*([0-9][0-9,.]*)", window)
        return safe_float(match.group(1).replace(",", "")) if match else 0.0

    liquidity = extract_after("Liquidity")
    total_tvl = extract_after("Total TVL")
    market_cap = extract_after("Market Cap")
    if liquidity <= 0:
        return {}
    return {
        "liquidity_usd": liquidity,
        "total_tvl_usd": total_tvl,
        "market_cap_usd": market_cap,
        "source": "e-Compass cross-DEX",
    }

def get_token_market_stats() -> Dict[str, Any]:
    data = get_json(f"{MVX_API}/tokens/{WOODY}")
    if not isinstance(data, dict):
        data = {}
    ecompass = get_ecompass_market_stats()
    holder_value = safe_int(data.get("accounts"), 0)
    if holder_value <= 0:
        count_data = get_json(f"{MVX_API}/tokens/{WOODY}/accounts/count")
        if isinstance(count_data, (int, float, str)):
            holder_value = safe_int(count_data, 0)
        elif isinstance(count_data, dict):
            holder_value = safe_int(count_data.get("count") or count_data.get("accounts"), 0)
    return {
        "holders": holder_value or None,
        "price_usd": safe_float(data.get("price")),
        "liquidity_usd": safe_float(ecompass.get("liquidity_usd")) or safe_float(data.get("totalLiquidity")),
        "total_tvl_usd": safe_float(ecompass.get("total_tvl_usd")),
        "market_cap_usd": safe_float(ecompass.get("market_cap_usd")) or safe_float(data.get("marketCap")),
        "volume_24h_usd": safe_float(data.get("totalVolume24h")),
        "liquidity_source": str(ecompass.get("source") or "MultiversX token API"),
    }

def get_holders_count() -> Optional[int]:
    stats = get_token_market_stats()
    holders = safe_int(stats.get("holders"), 0)
    return holders if holders > 0 else None


def get_liquidity_text() -> str:
    price = safe_float((get_best_price() or {}).get("price_usd"))
    liquidity = build_public_liquidity(price, get_public_pool_reserves())
    lines = []
    for pool in liquidity["pools"]:
        label = f"{pool.get('dex', 'DEX')} · {pool.get('pair', 'WOODY pool')}"
        value = pool.get("estimatedUsd")
        if value is None:
            reason = str(pool.get("reason") or "reserves could not be read")
            lines.append(f"• {label}: unavailable ({reason})")
        else:
            source = str(pool.get("reserveSource") or "")
            source_note = " · indexer estimate" if "DexScreener" in source else ""
            lines.append(f"• {label}: *${value:,.2f}*{source_note}")
    total = liquidity["totalUsd"]
    total_text = f"${total:,.2f}" if total is not None else "Unavailable"
    return (
        "💧 *WOODY Pool Liquidity Estimate*\n\n"
        + "\n".join(lines)
        + f"\n\nTotal: *{total_text}* across {liquidity['estimatedPoolCount']} readable pools."
    )


def get_price_text() -> str:
    best = get_best_price()
    if not best:
        return "💰 *WOODY Price*\n\nMarket feed temporarily unavailable."
    trades_1h = _recent_trades(1)
    buy_1h = sum(safe_float(x.get("usd")) for x in trades_1h if _entry_side(x) > 0)
    sell_1h = sum(safe_float(x.get("usd")) for x in trades_1h if _entry_side(x) < 0)
    mood = "Neutral"
    trend_icon = "⚪"
    if buy_1h > sell_1h * 1.1:
        mood = "Bullish"
        trend_icon = "🟢"
    elif sell_1h > buy_1h * 1.1:
        mood = "Defensive"
        trend_icon = "🔴"
    change_pct = ((buy_1h - sell_1h) / max(1.0, buy_1h + sell_1h)) * 100
    return (
        "💰 *WOODY Price*\n\n"
        f"Current: *${safe_float(best.get('price_usd')):.10f}*\n"
        f"≈ *{safe_float(best.get('price_egld')):.12f} EGLD*\n\n"
        f"DEX: *{best['source']}*\n"
        f"Trend: *{trend_icon} {mood}*\n"
        f"Flow change (1h): *{change_pct:+.1f}%*\n"
        f"Market mood: *{mood}*"
    )


def _estimate_token_context_price(token_id: str) -> Dict[str, Any]:
    if token_id == ONE:
        one_pool = next(
            (pool for pool in LP_POOLS
             if str(pool.get("lp_token") or "") == "WOODYONE-826f23"
             and str(pool.get("status") or "") == "active"),
            None,
        )
        if one_pool:
            snap = get_configured_pool_snapshot(one_pool)
            woody_price = safe_float((get_best_price() or {}).get("price_usd"))
            woody_reserve = safe_float(snap.get("woody_amount"))
            one_reserve = safe_float(snap.get("pair_amount"))
            if snap.get("ok") and woody_price > 0 and woody_reserve > 0 and one_reserve > 0:
                return {
                    "ok": True,
                    "price_usd": woody_reserve * woody_price / one_reserve,
                    "pool": _pool_label(one_pool),
                    "pool_status": "active",
                }

    for addr, label in WATCHED_POOLS.items():
        if addr == ONEDEX_POOL_ADDRESS:
            snap = get_pool_snapshot(addr, label)
            if not snap.get("ok"):
                continue
            token_amount = safe_float(snap.get("woody_amount")) if token_id == WOODY else (safe_float(snap.get("pair_amount")) if token_id == WEGLD else 0.0)
            wegld_amount = safe_float(snap.get("pair_amount"))
            if token_amount > 0 and token_id == WOODY and wegld_amount > 0:
                return {"ok": True, "price_usd": wegld_amount / token_amount * get_egld_usd(), "pool": label, "pool_status": "active"}
            continue
        res_map = reserves(addr)
        token_amount = find_token_amount(res_map, token_id)
        if token_amount <= 0:
            continue
        wegld_amount = find_token_amount(res_map, WEGLD)
        if wegld_amount > 0:
            egld_usd = get_egld_usd()
            price_egld = wegld_amount / token_amount
            return {
                "ok": True,
                "price_usd": price_egld * egld_usd,
                "pool": label,
                "pool_status": "active",
            }
        usdc_amount = find_token_amount(res_map, USDC_HINT)
        if usdc_amount > 0:
            return {
                "ok": True,
                "price_usd": usdc_amount / token_amount,
                "pool": label,
                "pool_status": "active",
            }
    return {"ok": False, "pool_status": "no readable pool"}


def build_market_context() -> Dict[str, Any]:
    woody = get_best_price() or {}
    egld_usd = get_egld_usd()
    trades = _recent_trades(24)
    buy_count = sum(1 for x in trades if _entry_side(x) > 0)
    sell_count = sum(1 for x in trades if _entry_side(x) < 0)
    market_mood = "neutral"
    if sell_count > buy_count * 1.25:
        market_mood = "caution"
    elif buy_count > sell_count * 1.15 and egld_usd > 0:
        market_mood = "bullish"

    ecosystem_activity = any(
        symbol(str(x.get("token", ""))).upper() in {"BOBER", "MEX", "JEX", "ONE"}
        for x in trades
    )

    token_context: Dict[str, Dict[str, Any]] = {}
    for label, token_id in MARKET_CONTEXT_TOKENS:
        token_context[label] = _estimate_token_context_price(token_id)

    return {
        "woody_price_usd": safe_float(woody.get("price_usd")),
        "egld_price_usd": egld_usd,
        "tokens": token_context,
        "market_mood": market_mood,
        "ecosystem_activity": ecosystem_activity,
        "volume_24h_usd": sum(safe_float(x.get("usd")) for x in trades),
    }


def get_market_context_text() -> str:
    ctx = build_market_context()
    bober = ctx["tokens"].get("BOBER", {})
    mex = ctx["tokens"].get("MEX", {})
    def fmt_row(name: str, data: Dict[str, Any]) -> str:
        if safe_float(data.get("price_usd")) > 0:
            return f"• {name}: *${safe_float(data.get('price_usd')):.8f}* ({data.get('pool', 'pool n/a')})"
        return f"• {name}: _context unavailable_ ({data.get('pool_status', 'n/a')})"
    return (
        "🌍 *WOODY Ecosystem Context*\n"
        "_AI ecosystem readout · public-safe_\n\n"
        f"• WOODY price: *${ctx['woody_price_usd']:.10f}*\n" if ctx["woody_price_usd"] > 0 else "🌍 *WOODY Ecosystem Context*\n_AI ecosystem readout · public-safe_\n\n• WOODY price: *N/A*\n"
    ) + (
        f"• EGLD price: *${ctx['egld_price_usd']:.4f}*\n"
        f"{fmt_row('BOBER', bober)}\n"
        f"{fmt_row('MEX', mex)}\n"
        f"• EGLD mood: *{ctx['market_mood']}*\n"
        f"• Liquidity stability: *stable-to-moderate*\n"
        f"• Trading activity quality: *{'healthy' if ctx['volume_24h_usd'] > 0 else 'low'}*\n"
        f"• 24h detected volume: *${ctx['volume_24h_usd']:,.2f}*"
    )


def get_token_supply() -> Tuple[float, float]:
    """
    Returns (total_supply, circulating_supply) when available.
    """
    data = get_json(f"{MVX_API}/tokens/{WOODY}")
    if not isinstance(data, dict):
        return 0.0, 0.0
    decimals = safe_int(data.get("decimals", 18), 18)
    total = amount_from_raw(data.get("supply", "0"), decimals)
    circulating = amount_from_raw(data.get("circulatingSupply", "0"), decimals)
    return total, circulating


def get_top_holders_text(limit: int = 10) -> str:
    params = {"size": 200}
    accounts = get_json(f"{MVX_API}/tokens/{WOODY}/accounts", params=params)
    if not isinstance(accounts, list):
        return "🏆 *Top Holders*\n\nI couldn't load holders right now."

    total_supply, circulating_supply = get_token_supply()
    denom = circulating_supply if circulating_supply > 0 else total_supply
    rows: List[Tuple[str, float]] = []
    for item in accounts:
        address = str(item.get("address") or "")
        if not is_real_wallet(address):
            continue
        bal = amount_from_raw(item.get("balance", "0"), item.get("decimals", 18))
        if bal <= 0:
            continue
        rows.append((address, bal))

    rows = sorted(rows, key=lambda x: x[1], reverse=True)[:limit]
    if not rows:
        return "🏆 *Top Holders*\n\nNo eligible holders after applying filters."

    lines = []
    for idx, (address, amount) in enumerate(rows, start=1):
        pct = (amount / denom * 100) if denom > 0 else 0.0
        lines.append(f"{idx}. `{short_wallet(address)}` • {amount:,.0f} WOODY • {pct:.2f}%")

    basis = "circulant" if circulating_supply > 0 else "total"
    return (
        "🏆 *Top Holders (real wallets)*\n"
        "_Filtered: tech/aggregators/pools/burn_\n\n"
        + "\n".join(lines)
        + f"\n\nSupply basis: *{basis}*"
    )


def update_volume_state(parsed: Dict[str, Any]) -> None:
    def resolved_usd_value() -> float:
        global LAST_KNOWN_WOODY_USD
        usd_value = safe_float(parsed.get("swap_usd_value"))
        woody_amount_value = safe_float(parsed.get("woody_amount"))
        quote_token_value = str(parsed.get("quote_token") or "")
        quote_amount_value = safe_float(parsed.get("quote_amount"))
        if usd_value <= 0 and woody_amount_value > 0:
            best = get_best_price()
            if best:
                usd_value = woody_amount_value * safe_float(best.get("price_usd"))
        if usd_value <= 0 and quote_token_value and quote_amount_value > 0:
            usd_value = token_usd_estimate(quote_token_value, quote_amount_value)
        if usd_value <= 0 and woody_amount_value > 0 and LAST_KNOWN_WOODY_USD > 0:
            usd_value = woody_amount_value * LAST_KNOWN_WOODY_USD
        if usd_value > 0 and woody_amount_value > 0:
            LAST_KNOWN_WOODY_USD = usd_value / woody_amount_value
        return usd_value

    wallet = str(parsed.get("wallet") or "")
    usd = resolved_usd_value()
    tx_type = str(parsed.get("type") or "")
    if not wallet:
        return
    if not is_real_wallet(wallet):
        return
    if usd > 0:
        parsed["swap_usd_value"] = usd

    slot = TOP_VOLUME.get(wallet, {"buy_usd": 0.0, "sell_usd": 0.0, "total_usd": 0.0, "tx_count": 0})
    if tx_type == "BUY":
        slot["buy_usd"] = safe_float(slot.get("buy_usd")) + usd
    elif tx_type == "SELL":
        slot["sell_usd"] = safe_float(slot.get("sell_usd")) + usd
    slot["total_usd"] = safe_float(slot.get("total_usd")) + usd
    slot["tx_count"] = safe_float(slot.get("tx_count")) + 1
    TOP_VOLUME[wallet] = slot

    VOLUME_HISTORY.append(
        {
            "ts": time.time(),
            "wallet": wallet,
            "type": 1.0 if tx_type == "BUY" else -1.0,
            "usd": usd,
        }
    )
    trim_old_volume_entries(48)
    save_runtime_state()


def update_last_alert(parsed: Dict[str, Any], message: str) -> None:
    tx_type = str(parsed.get("type") or "")
    if tx_type not in {"BUY", "SELL"}:
        return
    LAST_ALERTS[tx_type] = {
        "wallet": parsed.get("wallet", ""),
        "woody_amount": safe_float(parsed.get("woody_amount")),
        "quote_token": parsed.get("quote_token", ""),
        "quote_amount": safe_float(parsed.get("quote_amount")),
        "swap_usd_value": safe_float(parsed.get("swap_usd_value")),
        "dex": parsed.get("dex", "Unknown"),
        "root_hash": parsed.get("root_hash", ""),
        "time": int(time.time()),
        "message": message,
    }
    save_runtime_state()


def get_last_trade_text(tx_type: str) -> str:
    item = LAST_ALERTS.get(tx_type, {})
    emoji = "🟢" if tx_type == "BUY" else "🔴"
    if not item:
        return f"{emoji} *Last {tx_type.title()}*\n\nNo saved alert yet."
    dt = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(safe_int(item.get("time"), 0)))
    return (
        f"{emoji} *Last {tx_type.title()}*\n\n"
        f"👤 {short_wallet(str(item.get('wallet', '')))}\n"
        f"🪶 {safe_float(item.get('woody_amount')):,.2f} WOODY\n"
        f"💲 ${safe_float(item.get('swap_usd_value')):,.2f}\n"
        f"🏦 {item.get('dex', 'Unknown')}\n"
        f"🕒 {dt}\n"
        f"🔗 https://explorer.multiversx.com/transactions/{item.get('root_hash', '')}"
    )


def get_volume_24h_text() -> str:
    trim_old_volume_entries(24)
    def entry_side(entry: Dict[str, Any]) -> int:
        raw_type = entry.get("type")
        if isinstance(raw_type, str):
            upper = raw_type.upper()
            if upper == "BUY":
                return 1
            if upper == "SELL":
                return -1
        numeric_type = safe_float(raw_type)
        if numeric_type > 0:
            return 1
        if numeric_type < 0:
            return -1
        return 0

    total = sum(safe_float(x.get("usd")) for x in VOLUME_HISTORY)
    buys = sum(safe_float(x.get("usd")) for x in VOLUME_HISTORY if entry_side(x) > 0)
    sells = sum(safe_float(x.get("usd")) for x in VOLUME_HISTORY if entry_side(x) < 0)
    buy_trades = sum(1 for x in VOLUME_HISTORY if entry_side(x) > 0)
    sell_trades = sum(1 for x in VOLUME_HISTORY if entry_side(x) < 0)
    return (
        "📊 *24h Volume (estimated)*\n\n"
        f"Total: *${total:,.2f}*\n"
        f"Buy: *${buys:,.2f}*\n"
        f"Sell: *${sells:,.2f}*\n"
        f"Trades: *{len(VOLUME_HISTORY)}* (B {buy_trades} / S {sell_trades})"
    )


def _recent_trades(hours: int = 24) -> List[Dict[str, Any]]:
    cutoff = time.time() - (hours * 3600)
    return [x for x in VOLUME_HISTORY if safe_float(x.get("ts")) >= cutoff]


def _entry_side(entry: Dict[str, Any]) -> int:
    raw_type = entry.get("type")
    if isinstance(raw_type, str):
        upper = raw_type.upper()
        if upper == "BUY":
            return 1
        if upper == "SELL":
            return -1
    numeric_type = safe_float(raw_type)
    return 1 if numeric_type > 0 else (-1 if numeric_type < 0 else 0)


def _format_24h_change(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "unavailable"
    if not math.isfinite(number):
        return "unavailable"
    return f"{number:+.2f}%"


def _market_change_direction(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "unavailable"
    if not math.isfinite(number):
        return "unavailable"
    if number > 0.5:
        return "up"
    if number < -0.5:
        return "down"
    return "mostly flat"


def build_morning_market_report_text() -> str:
    """Build a source-labeled daily overview from live prices and observed data."""
    local_now = datetime.now(ZoneInfo(MORNING_BRIEF_TIMEZONE))
    market_prices = get_json(COINGECKO_DAILY_MARKET_API)
    if not isinstance(market_prices, dict):
        market_prices = {}
    global_response = get_json(COINGECKO_GLOBAL_MARKET_API)
    if not isinstance(global_response, dict):
        global_response = {}
    global_data = global_response.get("data")
    if not isinstance(global_data, dict):
        global_data = {}

    woody = get_best_price() or {}
    woody_price = safe_float(woody.get("price_usd"))
    egld_price = get_egld_usd()
    egld_data = market_prices.get("elrond-erd-2")
    if not isinstance(egld_data, dict):
        egld_data = {}
    bitcoin_data = market_prices.get("bitcoin")
    if not isinstance(bitcoin_data, dict):
        bitcoin_data = {}

    trades = _recent_trades(24)
    buys = [entry for entry in trades if _entry_side(entry) > 0]
    sells = [entry for entry in trades if _entry_side(entry) < 0]
    buy_usd = sum(safe_float(entry.get("usd")) for entry in buys)
    sell_usd = sum(safe_float(entry.get("usd")) for entry in sells)
    detected_volume = buy_usd + sell_usd
    if not trades:
        flow_summary = "No swaps detected by this bot in the last 24h."
    elif buy_usd > sell_usd * 1.15:
        flow_summary = "Detected WOODY flow leaned toward buys."
    elif sell_usd > buy_usd * 1.15:
        flow_summary = "Detected WOODY flow leaned toward sells."
    else:
        flow_summary = "Detected WOODY buy and sell flow was relatively balanced."

    pools = get_public_pool_reserves()
    liquidity = build_public_liquidity(woody_price, pools)
    liquidity_total = liquidity.get("totalUsd")
    estimated_pool_count = safe_int(liquidity.get("estimatedPoolCount"))
    pool_count = len(pools)

    market_cap_change = global_data.get("market_cap_change_percentage_24h_usd")
    btc_change = bitcoin_data.get("usd_24h_change")
    btc_dominance = None
    dominance = global_data.get("market_cap_percentage")
    if isinstance(dominance, dict):
        btc_dominance = dominance.get("btc")

    global_direction = _market_change_direction(market_cap_change)
    btc_direction = _market_change_direction(btc_change)
    if global_direction == btc_direction and global_direction in {"up", "down"}:
        market_readout = f"Broad market capitalization and BTC were both {global_direction} over 24h."
    elif global_direction != "unavailable" or btc_direction != "unavailable":
        market_readout = "Broad-market signals were mixed or mostly flat over 24h."
    else:
        market_readout = "Broad-market change data was unavailable."

    lines = [
        "🌅 *WOODY Morning Market Brief*",
        f"{local_now.strftime('%A, %d %B %Y · %H:%M %Z')}",
        "",
        "🪶 *WOODY · MultiversX*",
        f"Reference price: *${woody_price:.10f}* ({woody.get('source', 'source unavailable')})"
        if woody_price > 0 else "Reference price: *unavailable*",
        f"Bot-observed swaps, 24h: *{len(trades)}* · buys {len(buys)} / sells {len(sells)}",
        f"Bot-observed volume: *${detected_volume:,.2f}* · buys ${buy_usd:,.2f} / sells ${sell_usd:,.2f}",
        flow_summary,
        (
            f"Estimated visible LP liquidity: *${safe_float(liquidity_total):,.2f}* "
            f"({estimated_pool_count}/{pool_count} readable pools)."
            if liquidity_total is not None else
            f"Estimated visible LP liquidity: *unavailable* ({estimated_pool_count}/{pool_count} readable pools)."
        ),
        "",
        "⚡ *EGLD*",
        (
            f"Price: *${egld_price:,.4f}* · 24h: *{_format_24h_change(egld_data.get('usd_24h_change'))}*"
            if egld_price > 0 else
            f"Price: *unavailable* · CoinGecko 24h: *{_format_24h_change(egld_data.get('usd_24h_change'))}*"
        ),
        "",
        "🌍 *Overall market*",
        f"Global market cap, 24h: *{_format_24h_change(market_cap_change)}*",
        f"BTC price change, 24h: *{_format_24h_change(btc_change)}*",
        f"BTC dominance: *{safe_float(btc_dominance):.2f}%*" if btc_dominance is not None else "BTC dominance: *unavailable*",
        market_readout,
        "",
        "_Sources: CoinGecko for EGLD/BTC and global market indicators; WOODY price and liquidity from monitored MultiversX pools. WOODY volume counts only swaps detected by this bot. Estimates are not investment advice._",
    ]
    return "\n".join(lines)


def get_market_summary_text(hours: int = 24) -> str:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]
    total_usd = sum(safe_float(x.get("usd")) for x in trades)
    biggest_buy = max((safe_float(x.get("usd")) for x in buys), default=0.0)
    biggest_sell = max((safe_float(x.get("usd")) for x in sells), default=0.0)
    dex_histogram: Dict[str, int] = {}
    for side in ("BUY", "SELL"):
        dex = str(LAST_ALERTS.get(side, {}).get("dex", "")).strip()
        if dex:
            dex_histogram[dex] = dex_histogram.get(dex, 0) + 1
    dominant_dex = max(dex_histogram.items(), key=lambda x: x[1])[0] if dex_histogram else "Unknown"
    sentiment = "bullish" if len(buys) > len(sells) else ("bearish" if len(sells) > len(buys) else "neutral")
    logger.info("MARKET SUMMARY GENERATED")
    ratio = len(buys) / max(1, len(sells))
    energy = "High" if total_usd > WHALE_ALERT_USD * 8 else ("Medium" if total_usd > BIG_ALERT_USD * 4 else "Low")
    pressure = "Buy pressure" if ratio > 1.15 else ("Sell pressure" if ratio < 0.9 else "Balanced")
    return (
        "📈 *Market Summary*\n\n"
        f"Dominant DEX: *{dominant_dex}*\n"
        f"Volume trend: *${total_usd:,.2f} / {hours}h*\n"
        f"Buy/Sell ratio: *{ratio:.2f}x*\n"
        f"Strongest wallet activity: *BUY ${biggest_buy:,.0f} · SELL ${biggest_sell:,.0f}*\n"
        f"Market direction: *{sentiment.title()}*\n"
        f"Market energy: *{energy}*\n"
        f"Volume pressure: *{pressure}*\n"
        f"Trend state: *{'Expansion' if energy != 'Low' else 'Consolidation'}*"
    )


def get_ai_analysis_text(hours: int = 24) -> str:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]
    buy_volume = sum(safe_float(x.get("usd")) for x in buys)
    sell_volume = sum(safe_float(x.get("usd")) for x in sells)
    whale_buy = max((safe_float(x.get("usd")) for x in buys), default=0.0) >= WHALE_ALERT_USD
    whale_sell = max((safe_float(x.get("usd")) for x in sells), default=0.0) >= WHALE_ALERT_USD
    recent_6h_volume = sum(safe_float(x.get("usd")) for x in _recent_trades(6))
    old_6h_volume = max(0.0, sum(safe_float(x.get("usd")) for x in _recent_trades(12)) - recent_6h_volume)
    bullets: List[str] = []
    if len(buys) > len(sells):
        bullets.append("• bullish pressure")
    elif len(sells) > len(buys):
        bullets.append("• sell pressure")
    else:
        bullets.append("• balanced pressure")
    if whale_buy:
        bullets.append("• accumulation detected")
    if whale_sell:
        bullets.append("• caution")
    if recent_6h_volume > old_6h_volume and recent_6h_volume > 0:
        bullets.append("• increased activity")
    bullets.append(f"• buy volume ${buy_volume:,.2f} vs sell volume ${sell_volume:,.2f}")
    confidence = max(35, min(92, int(55 + (buy_volume - sell_volume) / max(1.0, buy_volume + sell_volume) * 40)))
    outlook = "NEUTRAL-BULLISH" if confidence >= 60 else ("NEUTRAL" if confidence >= 48 else "DEFENSIVE")
    bullets.append(f"• liquidity behavior: {'stable across major pools' if sum(str(p.get('status') or '') == 'active' for p in LP_POOLS) > 1 else 'limited data'}")
    bullets.append(f"• holders trend: {'stable' if (PENDING_HOLDER_VALUE or 0) >= (LAST_HOLDERS_COUNT or 0) else 'soft decline'}")
    logger.info("AI ANALYSIS GENERATED")
    return "🧠 *WOODY AI Analysis*\n\n" + "\n".join(bullets) + f"\n\nAI Confidence: *{confidence}/100*\nShort-term outlook: *{outlook}*"


def build_risk_radar(hours: int = 24) -> Dict[str, Any]:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]
    buy_volume = sum(safe_float(x.get("usd")) for x in buys)
    sell_volume = sum(safe_float(x.get("usd")) for x in sells)
    total_volume = buy_volume + sell_volume

    whale_sell = max((safe_float(x.get("usd")) for x in sells), default=0.0) >= WHALE_ALERT_USD
    pool_snapshots = get_active_lp_pool_snapshots()
    readable_pools = sum(1 for snap in pool_snapshots if snap.get("ok"))
    missing_readable_pools = readable_pools == 0
    partial_liquidity = 0 < readable_pools < len(pool_snapshots)

    warnings = get_diagnostic_warnings()
    ws_or_api_instability = (not WS_CONNECTED) or any("API" in warning or "timeout" in warning for warning in warnings)

    recent_2h = _recent_trades(2)
    low_recent_activity = len(recent_2h) < 3 or sum(safe_float(x.get("usd")) for x in recent_2h) < BIG_ALERT_USD

    holder_decline = False
    if LAST_HOLDERS_COUNT is not None and PENDING_HOLDER_VALUE is not None:
        holder_decline = PENDING_HOLDER_VALUE < LAST_HOLDERS_COUNT

    detected: List[str] = []
    score = 0

    if sell_volume > buy_volume * 1.15 and total_volume > 0:
        detected.append("increased sell pressure")
        score += 18
    if whale_sell:
        detected.append("whale sell activity detected")
        score += 20
    if partial_liquidity:
        detected.append("partial liquidity visibility")
        score += 14
    if missing_readable_pools:
        detected.append("missing readable pools")
        score += 22
    if ws_or_api_instability:
        detected.append("websocket/API instability")
        score += 16
    if low_recent_activity:
        detected.append("low recent activity")
        score += 10
    if holder_decline:
        detected.append("holder decline signal")
        score += 12

    if score >= 55:
        risk_level = "HIGH"
        suggestion = "Reduce exposure to noise and wait for stronger confirmation."
    elif score >= 28:
        risk_level = "MEDIUM"
        suggestion = "Monitor next market moves carefully."
    else:
        risk_level = "LOW"
        suggestion = "Few configured risk markers detected; limited observations can hide risks."

    return {"level": risk_level, "score": min(100, score), "detected": detected,
            "suggestion": suggestion, "windowHours": hours, "sampleCount": len(trades)}


def get_risk_radar_text(hours: int = 24) -> str:
    signal = build_risk_radar(hours)
    reasons = "\n".join(f"• {item}" for item in signal["detected"]) or "• no major risk markers detected"
    return ("⚠️ *WOODY Risk Radar*\n\n"
            f"Risk Level: *{signal['level']}*\nRisk Score: *{signal['score']}/100*\n\n"
            f"Detected:\n{reasons}\n\nBased on monitored activity; a low score is not a safety guarantee.")


def get_accumulation_detection_text(hours: int = 24) -> str:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]

    buy_volume = sum(safe_float(x.get("usd")) for x in buys)
    sell_volume = sum(safe_float(x.get("usd")) for x in sells)
    total_volume = buy_volume + sell_volume

    buy_ratio = buy_volume / max(1.0, total_volume)
    sell_pressure = sell_volume / max(1.0, total_volume)

    small_medium_buy_count = sum(
        1 for x in buys if MIN_ALERT_USD <= safe_float(x.get("usd")) <= WHALE_ALERT_USD
    )
    repeated_buy_activity = len(buys) >= 5 and small_medium_buy_count >= max(3, int(len(buys) * 0.45))

    whale_buy_volume = sum(
        safe_float(x.get("usd")) for x in buys if safe_float(x.get("usd")) >= WHALE_ALERT_USD
    )
    whale_sell_volume = sum(
        safe_float(x.get("usd")) for x in sells if safe_float(x.get("usd")) >= WHALE_ALERT_USD
    )
    whale_accumulation = whale_buy_volume > whale_sell_volume * 1.10 and whale_buy_volume > 0

    top_wallets = [
        (wallet, slot)
        for wallet, slot in TOP_VOLUME.items()
        if is_real_wallet(wallet)
    ]
    top_wallets = sorted(top_wallets, key=lambda x: safe_float(x[1].get("total_usd")), reverse=True)[:8]

    wallet_buyers = 0
    concentration_total = 0.0
    concentration_buy = 0.0
    for _, slot in top_wallets:
        b = safe_float(slot.get("buy_usd"))
        t = safe_float(slot.get("total_usd"))
        if b > safe_float(slot.get("sell_usd")):
            wallet_buyers += 1
        concentration_total += t
        concentration_buy += b

    buyer_concentration_ok = (wallet_buyers >= max(2, len(top_wallets) // 2)) if top_wallets else False
    wallet_concentration_bias = concentration_buy / max(1.0, concentration_total)

    recent_6h = _recent_trades(6)
    older_6h = [x for x in _recent_trades(12) if safe_float(x.get("ts")) < (time.time() - 6 * 3600)]
    recent_6h_buys = sum(1 for x in recent_6h if _entry_side(x) > 0)
    older_6h_buys = sum(1 for x in older_6h if _entry_side(x) > 0)
    activity_consistent = recent_6h_buys >= max(2, int(older_6h_buys * 0.7)) if older_6h else recent_6h_buys >= 2

    holder_growth = 0
    if LAST_HOLDERS_COUNT is not None and PENDING_HOLDER_VALUE is not None:
        holder_growth = PENDING_HOLDER_VALUE - LAST_HOLDERS_COUNT

    pool_snapshots = get_active_lp_pool_snapshots()
    readable_pools = [snap for snap in pool_snapshots if snap.get("ok")]
    stable_liquidity = len(readable_pools) >= max(1, len(pool_snapshots) // 2)

    score = 40
    detected: List[str] = []

    if buy_ratio >= 0.58 and buy_volume > 0:
        score += 14
        detected.append("repeated buy activity" if repeated_buy_activity else "buy flow dominance")
    if repeated_buy_activity:
        score += 10
    if sell_pressure <= 0.40 and total_volume > 0:
        score += 12
        detected.append("low sell pressure")
    if holder_growth > 0:
        score += min(12, holder_growth * 2)
        detected.append("gradual holder growth")
    if whale_accumulation:
        score += 12
        detected.append("whale accumulation")
    if buyer_concentration_ok and wallet_concentration_bias >= 0.52:
        score += 8
        detected.append("wallet concentration favors buys")
    if activity_consistent:
        score += 8
        detected.append("consistent activity cadence")
    if stable_liquidity:
        score += 6
        detected.append("stable liquidity")

    if total_volume < BIG_ALERT_USD:
        score -= 8
    if sell_pressure >= 0.52 and total_volume > 0:
        score -= 16

    score = max(0, min(100, int(score)))

    if score >= 78:
        level = "STRONG"
        interpretation = "Market structure suggests possible smart money accumulation behavior."
    elif score >= 62:
        level = "MODERATE"
        interpretation = "Market structure suggests controlled accumulation behavior."
    elif score >= 46:
        level = "NEUTRAL"
        interpretation = "Signals are mixed; accumulation is present but not decisive."
    else:
        level = "WEAK"
        interpretation = "Accumulation signals are weak or absent right now."

    if not detected:
        detected = ["no clear accumulation edge yet"]

    logger.info("ACCUMULATION DETECTION GENERATED | level=%s confidence=%s detected=%s", level, score, len(detected))
    return (
        "🧠 *WOODY Accumulation Detection*\n\n"
        f"Accumulation Level: *{level}*\n"
        f"Confidence: *{score}/100*\n\n"
        "Detected:\n"
        + "\n".join(f"• {item}" for item in detected[:6])
        + "\n\nAI Interpretation:\n"
        + interpretation
    )
def build_market_pulse(hours: int = 24) -> Dict[str, Any]:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]
    buy_volume = sum(safe_float(x.get("usd")) for x in buys)
    sell_volume = sum(safe_float(x.get("usd")) for x in sells)
    total_volume = buy_volume + sell_volume

    pool_snapshots = get_active_lp_pool_snapshots()
    readable_pools = sum(1 for snap in pool_snapshots if snap.get("ok"))
    whales_buy = max((safe_float(x.get("usd")) for x in buys), default=0.0) >= WHALE_ALERT_USD

    recent_6h = sum(safe_float(x.get("usd")) for x in _recent_trades(6))
    previous_6h = max(0.0, sum(safe_float(x.get("usd")) for x in _recent_trades(12)) - recent_6h)

    score = 50
    reasons: List[str] = []

    if buy_volume > sell_volume * 1.12 and total_volume > 0:
        score += 16
        reasons.append("buy volume exceeds sell volume")
    elif sell_volume > buy_volume * 1.12 and total_volume > 0:
        score -= 16
        reasons.append("sell volume dominates recent flow")
    else:
        reasons.append("buy/sell flow is relatively balanced")

    if readable_pools == len(pool_snapshots) and pool_snapshots:
        score += 10
        reasons.append("reserves readable across tracked pools")
    elif readable_pools > 0:
        score += 2
        reasons.append("liquidity partially visible")
    else:
        score -= 14
        reasons.append("liquidity visibility is weak")

    if whales_buy:
        score += 8
        reasons.append("whale accumulation detected")

    if recent_6h > previous_6h and recent_6h > 0:
        score += 8
        activity = "Rising"
        reasons.append("recent activity is accelerating")
    elif recent_6h > 0:
        activity = "Stable"
    else:
        score -= 10
        activity = "Low"
        reasons.append("activity is currently low")

    score = max(0, min(100, int(score)))
    mood = "Bullish" if score >= 68 else ("Balanced" if score >= 45 else "Defensive")
    trend_strength = "Strong" if score >= 78 else ("Moderate" if score >= 55 else "Weak")

    return {"score": score, "mood": mood, "activity": activity, "trendStrength": trend_strength,
            "reasons": reasons, "windowHours": hours, "sampleCount": len(trades)}


def get_market_pulse_text(hours: int = 24) -> str:
    signal = build_market_pulse(hours)
    reasons = "\n".join(f"• {reason}" for reason in signal["reasons"][:4])
    return ("🧠 *WOODY Market Pulse*\n\n"
            f"Pulse Score: *{signal['score']}/100*\nMood: *{signal['mood']}*\n"
            f"Trend Strength: *{signal['trendStrength']}*\nActivity: *{signal['activity']}*\n\nReasons:\n{reasons}")


def get_fake_pump_detection_text(hours: int = 24) -> str:
    trades = _recent_trades(hours)
    buys = [x for x in trades if _entry_side(x) > 0]
    sells = [x for x in trades if _entry_side(x) < 0]

    buy_volume = sum(safe_float(x.get("usd")) for x in buys)
    sell_volume = sum(safe_float(x.get("usd")) for x in sells)
    total_volume = buy_volume + sell_volume

    recent_3h_volume = sum(safe_float(x.get("usd")) for x in _recent_trades(3))
    previous_9h_trades = [x for x in _recent_trades(12) if safe_float(x.get("ts")) < (time.time() - 3 * 3600)]
    previous_9h_volume = sum(safe_float(x.get("usd")) for x in previous_9h_trades)
    volume_spike = recent_3h_volume > max(BIG_ALERT_USD * 1.5, previous_9h_volume * 0.8) and recent_3h_volume > 0

    buy_pressure_ratio = buy_volume / max(1.0, sell_volume)
    aggressive_buy_pressure = buy_pressure_ratio >= 1.8 and buy_volume >= BIG_ALERT_USD

    pool_snapshots = get_active_lp_pool_snapshots()
    readable_pools = [snap for snap in pool_snapshots if snap.get("ok")]
    weak_or_partial_liquidity = len(readable_pools) < len(pool_snapshots) or sum(safe_float(s.get("pool_value_usd")) for s in readable_pools) < BIG_ALERT_USD * 4

    whale_buys = [safe_float(x.get("usd")) for x in buys if safe_float(x.get("usd")) >= WHALE_ALERT_USD]
    whale_sells = [safe_float(x.get("usd")) for x in sells if safe_float(x.get("usd")) >= WHALE_ALERT_USD]
    rapid_whale_rotation = bool(whale_buys and whale_sells and abs(sum(whale_buys) - sum(whale_sells)) <= max(1.0, (sum(whale_buys) + sum(whale_sells)) * 0.35))

    wallet_trade_counts: Dict[str, int] = {}
    for entry in trades:
        wallet = str(entry.get("wallet") or "").strip()
        if wallet and is_real_wallet(wallet):
            wallet_trade_counts[wallet] = wallet_trade_counts.get(wallet, 0) + 1
    repeated_wallet_activity = any(count >= 3 for count in wallet_trade_counts.values())

    abnormal_volatility = False
    if total_volume > 0 and len(trades) >= 6:
        avg_trade = total_volume / max(1, len(trades))
        max_trade = max((safe_float(x.get("usd")) for x in trades), default=0.0)
        abnormal_volatility = max_trade >= avg_trade * 4

    holder_growth: Optional[int] = None
    if LAST_HOLDERS_COUNT is not None and PENDING_HOLDER_VALUE is not None:
        holder_growth = PENDING_HOLDER_VALUE - LAST_HOLDERS_COUNT
    low_holder_growth_high_volume = (
        holder_growth is not None
        and holder_growth <= 1
        and total_volume >= BIG_ALERT_USD * 2
    )

    possible_dump_risk_after_hype = aggressive_buy_pressure and (rapid_whale_rotation or len(sells) >= max(2, len(buys) // 2))

    score = 18
    detected: List[str] = []

    if volume_spike:
        score += 14
        detected.append("sudden volume spike")
    if aggressive_buy_pressure:
        score += 12
        detected.append("aggressive short-term buy pressure")
    if weak_or_partial_liquidity:
        score += 15
        detected.append("weak liquidity depth")
    if rapid_whale_rotation:
        score += 12
        detected.append("rapid whale buy/sell rotation")
    if repeated_wallet_activity:
        score += 10
        detected.append("repeated wallet activity")
    if abnormal_volatility:
        score += 10
        detected.append("abnormal volatility")
    if low_holder_growth_high_volume:
        score += 11
        detected.append("low holder expansion")
    if possible_dump_risk_after_hype:
        score += 16
        detected.append("possible dump risk after hype")

    confidence = max(0, min(100, int(score)))

    if confidence >= 82:
        status = "HIGH DUMP RISK"
        interpretation = "Momentum looks unstable and vulnerable to sharp downside after hype-driven flows."
    elif confidence >= 64:
        status = "POSSIBLE FAKE PUMP"
        interpretation = "Current structure suggests unstable momentum with elevated dump risk."
    elif confidence >= 45:
        status = "SPECULATIVE MOMENTUM"
        interpretation = "Momentum is active but speculative. Confirmation from liquidity and holder growth is still weak."
    else:
        status = "FEW RISK MARKERS"
        interpretation = "Few monitored risk markers are present. Low activity or missing observations can limit this assessment."

    if not detected:
        detected = ["no strong fake pump markers detected"]

    logger.info("FAKE PUMP DETECTION GENERATED")
    return (
        "⚠️ *WOODY Fake Pump Detection*\n\n"
        f"Status: *{status}*\n"
        f"Risk marker score: *{confidence}/100*\n\n"
        "Detected:\n"
        + "\n".join(f"• {item}" for item in detected[:6])
        + "\n\nAI Interpretation:\n"
        + interpretation
    )


def get_accumulation_detection_payload(hours: int = 24) -> Dict[str, Any]:
    text = get_accumulation_detection_text(hours)
    confidence = 0
    for token in text.splitlines():
        if "Confidence:" in token:
            confidence = safe_int(token.split("*")[1].split("/")[0], 0)
            break
    level = "LOW"
    if confidence >= 78:
        level = "HIGH"
    elif confidence >= 58:
        level = "MODERATE"
    return {"level": level, "confidence": confidence}


def get_fake_pump_detection_payload(hours: int = 24) -> Dict[str, Any]:
    text = get_fake_pump_detection_text(hours)
    status = "FEW RISK MARKERS"
    confidence = 0
    for token in text.splitlines():
        if token.startswith("Status:"):
            status = token.split("*")[1]
        if token.startswith(("Risk marker score:", "Confidence:")):
            confidence = safe_int(token.split("*")[1].split("/")[0], 0)
    return {"status": status, "confidence": confidence, "riskScore": confidence, "sampleCount": len(_recent_trades(hours))}


def get_onedex_woody_one_public_quote() -> Dict[str, Any]:
    """Independent DEX indexer quote for public estimates only, never rewards."""
    url = "https://api.dexscreener.com/latest/dex/search"
    data = get_json(url, params={"q": "WOODY ONE"})
    if not isinstance(data, dict):
        return {"ok": False, "reason": "DexScreener unavailable"}
    expected_pair = ONEDEX_POOL_ADDRESS + "-WOODYONE-826f23"
    matches = [
        p for p in data.get("pairs", []) if isinstance(p, dict)
        and p.get("chainId") == "multiversx"
        and p.get("dexId") == "onedex"
        and p.get("pairAddress", "").lower() == expected_pair.lower()
        and (p.get("baseToken") or {}).get("address") == WOODY
        and (p.get("quoteToken") or {}).get("address") == ONE
    ]
    if len(matches) != 1:
        return {"ok": False, "reason": "Exact WOODY/ONE pair not uniquely verified"}
    liq = matches[0].get("liquidity") or {}
    woody = safe_float(liq.get("base"))
    one = safe_float(liq.get("quote"))
    if woody <= 0 or one <= 0:
        return {"ok": False, "reason": "WOODY/ONE indexer reserves unavailable"}
    return {"ok": True, "woody_amount": woody, "pair_amount": one,
            "pair_symbol": "ONE", "pair_token": ONE,
            "reserve_source": "DexScreener public indexer (indicative; not on-chain verified)"}


def get_onedex_woody_bober_public_quote() -> Dict[str, Any]:
    """Read the exact OneDex WOODY/BOBER pair from DexScreener for indicative reserve valuation."""
    url = "https://api.dexscreener.com/latest/dex/search"
    data = get_json(url, params={"q": "WOODY BOBER"})
    if not isinstance(data, dict):
        return {"ok": False, "reason": "DexScreener unavailable"}
    expected_pair = ONEDEX_POOL_ADDRESS + "-WOODYBOBER-1a1703"
    matches = [
        p for p in data.get("pairs", []) if isinstance(p, dict)
        and p.get("chainId") == "multiversx"
        and p.get("dexId") == "onedex"
        and str(p.get("pairAddress") or "").lower() == expected_pair.lower()
        and (p.get("baseToken") or {}).get("address") == WOODY
        and (p.get("quoteToken") or {}).get("address") == BOBER
    ]
    if len(matches) != 1:
        return {"ok": False, "reason": "Exact OneDex WOODY/BOBER pair not uniquely verified"}
    liquidity = matches[0].get("liquidity") or {}
    woody = safe_float(liquidity.get("base"))
    bober = safe_float(liquidity.get("quote"))
    if woody <= 0 or bober <= 0:
        return {"ok": False, "reason": "OneDex WOODY/BOBER indexer reserves unavailable"}
    return {
        "ok": True,
        "woody_amount": woody,
        "pair_amount": bober,
        "pair_symbol": "BOBER",
        "pair_token": BOBER,
        "reserve_source": "DexScreener public indexer (indicative; not on-chain verified)",
    }


def _fetch_public_pool_reserves() -> List[Dict[str, Any]]:
    """Fetch observed on-chain reserves, never estimated TVL as verified liquidity."""
    pools = []
    seen = set()
    for pool in LP_POOLS:
        address = str(pool.get("pair_address") or "").strip()
        lp_id = str(pool.get("lp_token") or "")
        monitor_only = bool(pool.get("monitor_liquidity"))
        if (str(pool.get("status") or "") != "active" and not monitor_only) or not address:
            continue
        # OneDex stores many pairs in one smart contract; deduplicate pair IDs,
        # not the shared contract address.
        key = f"{address}:{lp_id}" if str(pool.get("dex") or "") == "OneDex" else address
        if key in seen:
            continue
        seen.add(key)
        snap = get_configured_pool_snapshot(pool)
        if not snap.get("ok"):
            pools.append({"dex": str(pool.get("dex") or "DEX"), "pair": str(pool.get("name") or "WOODY pool"), "address": address, "status": "unavailable", "reason": str(snap.get("reason") or "pool data unavailable"), "valuation": "not_verified"})
            continue
        woody_amount = safe_float(snap.get("woody_amount"))
        quote_amount = safe_float(snap.get("pair_amount"))
        quote_symbol = str(snap.get("pair_symbol") or "").strip()
        if woody_amount <= 0 or quote_amount <= 0 or not quote_symbol:
            pools.append({
                "dex": str(pool.get("dex") or "DEX"),
                "pair": str(pool.get("name") or "WOODY pool"),
                "address": address,
                "status": "unavailable",
                "reason": "Pool reserves are incomplete or unreadable",
                "valuation": "not_verified",
            })
            continue
        pools.append({
            "dex": str(pool.get("dex") or "DEX"),
            "pair": f"WOODY/{quote_symbol}",
            "address": address,
            "woodyReserve": woody_amount,
            "quoteReserve": quote_amount,
            "quoteSymbol": quote_symbol,
            "reserveSource": str(snap.get("reserve_source") or "MultiversX on-chain account balances"),
            "monitorOnly": bool(pool.get("monitor_liquidity")),
            "valuation": "not_verified",
        })
    return pools


def _pool_reserves_have_readable_data(pools: List[Dict[str, Any]]) -> bool:
    return any(
        safe_float(pool.get("woodyReserve")) > 0
        and safe_float(pool.get("quoteReserve")) > 0
        for pool in pools
    )


def _refresh_public_pool_reserves_cache() -> None:
    global PUBLIC_POOL_RESERVES_CACHE, PUBLIC_POOL_RESERVES_CACHE_REFRESHING
    try:
        pools = _fetch_public_pool_reserves()
        if _pool_reserves_have_readable_data(pools):
            with PUBLIC_POOL_RESERVES_CACHE_LOCK:
                PUBLIC_POOL_RESERVES_CACHE = (pools, time.monotonic())
    except Exception:
        logger.exception("Failed to refresh public pool reserves cache")
    finally:
        with PUBLIC_POOL_RESERVES_CACHE_LOCK:
            PUBLIC_POOL_RESERVES_CACHE_REFRESHING = False


def get_public_pool_reserves() -> List[Dict[str, Any]]:
    """Return a recent pool snapshot and refresh stale data without blocking callers."""
    global PUBLIC_POOL_RESERVES_CACHE, PUBLIC_POOL_RESERVES_CACHE_REFRESHING

    with PUBLIC_POOL_RESERVES_CACHE_LOCK:
        now = time.monotonic()
        cached = PUBLIC_POOL_RESERVES_CACHE
        if cached is not None:
            pools, cached_at = cached
            age = max(0, int(now - cached_at))
            if age >= PUBLIC_POOL_RESERVES_CACHE_TTL_SECONDS:
                if not PUBLIC_POOL_RESERVES_CACHE_REFRESHING:
                    PUBLIC_POOL_RESERVES_CACHE_REFRESHING = True
                    threading.Thread(
                        target=_refresh_public_pool_reserves_cache,
                        name="pool-reserves-refresh",
                        daemon=True,
                    ).start()
            return [
                {**pool, "snapshotAgeSeconds": age}
                for pool in pools
            ]

        # There is no previous snapshot on first startup, so fetch once synchronously.
        pools = _fetch_public_pool_reserves()
        if _pool_reserves_have_readable_data(pools):
            PUBLIC_POOL_RESERVES_CACHE = (pools, time.monotonic())
        return pools


def build_public_liquidity(woody_price: float, pools: List[Dict[str, Any]]) -> Dict[str, Any]:
    valued = []
    for pool in pools:
        item = dict(pool)
        readable = safe_float(pool.get("woodyReserve")) > 0 and safe_float(pool.get("quoteReserve")) > 0
        item["estimatedUsd"] = 2 * woody_price * safe_float(pool.get("woodyReserve")) if readable and woody_price > 0 else None
        valued.append(item)
    estimates = [p["estimatedUsd"] for p in valued if p["estimatedUsd"] is not None]
    return {"totalUsd": sum(estimates) if estimates else None,
            "source": "configured pool reserve feeds × WOODY reference price",
            "valuation": "estimated; reserve feeds may be on-chain or public indexers, and quote-token USD prices are not independently valued",
            "estimatedPoolCount": len(estimates), "pools": valued}


def build_dashboard_status_payload() -> Dict[str, Any]:
    token = DASHBOARD_BUILD_CACHE.set({})
    try:
        return _build_dashboard_status_payload()
    finally:
        DASHBOARD_BUILD_CACHE.reset(token)


def _build_dashboard_status_payload() -> Dict[str, Any]:
    rec = build_ai_recommendation()
    token_stats = get_token_market_stats()
    trim_old_volume_entries(24)
    tracked_volume_24h_usd = sum(safe_float(entry.get("usd")) for entry in VOLUME_HISTORY)
    pools = get_public_pool_reserves()
    woody_price = safe_float(rec["price_usd"])
    liquidity = build_public_liquidity(woody_price, pools)
    holders_count = safe_int(token_stats.get("holders"), 0) or LAST_HOLDERS_COUNT
    return {
        "marketPulse": build_market_pulse(),
        "riskRadar": build_risk_radar(),
        "walletIntelligence": {
            "signal": rec["recommendation"],
            "confidence": rec["confidence"],
            "risk": rec["risk"],
            "reason": rec["reason"],
        },
        "accumulation": get_accumulation_detection_payload(),
        "fakePump": get_fake_pump_detection_payload(),
        "price": {"usd": rec["price_usd"]},
        "liquidity": liquidity,
        "holders": {"count": holders_count},
        "volume24hUsd": tracked_volume_24h_usd,
        "volume": {"usd": tracked_volume_24h_usd, "source": "WOODY Monitor detected trades",
                   "tradeCount": len(VOLUME_HISTORY), "windowHours": 24,
                   "reportedApiUsd": token_stats.get("volume_24h_usd")},
        "updatedAt": int(time.time()),
    }


def write_dashboard_status_json() -> None:
    payload = build_dashboard_status_payload()
    os.makedirs(os.path.dirname(PUBLIC_STATUS_FILE) or ".", exist_ok=True)
    temporary = f"{PUBLIC_STATUS_FILE}.tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(temporary, PUBLIC_STATUS_FILE)
    logger.info("WOODY DASHBOARD JSON UPDATED")




async def woody_app_handler(_: web.Request) -> web.Response:
    logger.info("WOODY APP REDIRECT SERVED")
    return web.HTTPFound(location=WOODY_APP_URL)


async def status_json_handler(_: web.Request) -> web.Response:
    payload: Dict[str, Any]
    try:
        with open(PUBLIC_STATUS_FILE, "r", encoding="utf-8") as status_file:
            cached_payload = json.load(status_file)
        if not isinstance(cached_payload, dict) or not cached_payload.get("updatedAt"):
            raise ValueError("Invalid public status file")
        payload = cached_payload
    except (OSError, ValueError):
        return web.json_response(
            {"available": False, "reason": "status_initializing"},
            status=503,
            headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"},
        )
    payload = dict(payload)
    updated_at = safe_int(payload.get("updatedAt"), 0)
    age = time.time() - updated_at if updated_at else None
    payload["freshness"] = {
        "ageSeconds": max(0, int(age)) if age is not None else None,
        "stale": age is None or age > PUBLIC_STATUS_MAX_AGE_SECONDS or age < -60,
    }
    logger.info("PUBLIC STATUS ENDPOINT SERVED")
    return web.json_response(payload, content_type="application/json", headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})


def start_public_status_server() -> None:
    app = web.Application()
    app.router.add_get("/status.json", status_json_handler)
    app.router.add_get("/", woody_app_handler)
    app.router.add_get("/app", woody_app_handler)
    logger.info("Starting public status endpoint on %s:%s", PUBLIC_STATUS_HOST, PUBLIC_STATUS_PORT)
    web.run_app(app, host=PUBLIC_STATUS_HOST, port=PUBLIC_STATUS_PORT, handle_signals=False)

def build_ai_recommendation() -> Dict[str, Any]:
    best = get_best_price()
    last_buy = LAST_ALERTS.get("BUY", {})
    last_sell = LAST_ALERTS.get("SELL", {})
    warnings = get_diagnostic_warnings()

    volume_24h = sum(safe_float(x.get("usd")) for x in _recent_trades(24))
    recent_trades = _recent_trades(24)
    buy_usd = sum(safe_float(x.get("usd")) for x in recent_trades if _entry_side(x) > 0)
    sell_usd = sum(safe_float(x.get("usd")) for x in recent_trades if _entry_side(x) < 0)

    top_wallets = [
        (wallet, safe_float(slot.get("total_usd")))
        for wallet, slot in TOP_VOLUME.items()
        if is_real_wallet(wallet)
    ]
    top_wallets.sort(key=lambda x: x[1], reverse=True)
    top_wallets = top_wallets[:3]

    liquidity_snapshots = get_active_lp_pool_snapshots()
    liquidity_ok = sum(1 for s in liquidity_snapshots if s.get("ok"))
    total_liquidity_usd = sum(safe_float(s.get("pool_value_usd")) for s in liquidity_snapshots if s.get("ok"))

    holders_delta = 0
    if LAST_HOLDERS_COUNT is not None and PENDING_HOLDER_VALUE is not None:
        holders_delta = PENDING_HOLDER_VALUE - LAST_HOLDERS_COUNT

    market_ctx = build_market_context()
    score = 50
    if buy_usd > sell_usd * 1.15:
        score += 12
    elif sell_usd > buy_usd * 1.15:
        score -= 12

    if volume_24h >= WHALE_ALERT_USD * 20:
        score += 8
    elif volume_24h < BIG_ALERT_USD * 2:
        score -= 8

    if liquidity_ok == len(liquidity_snapshots) and total_liquidity_usd > 0:
        score += 12
    elif liquidity_ok == 0:
        score -= 20
    else:
        score -= 6

    score += max(-8, min(8, holders_delta * 2))
    score -= min(20, len(warnings) * 5)
    if market_ctx["egld_price_usd"] > 0:
        score += 4 if market_ctx["market_mood"] == "bullish" else 0
        score -= 6 if market_ctx["market_mood"] == "caution" else 0
    if market_ctx["ecosystem_activity"]:
        score += 3
    confidence = max(0, min(100, int(score)))

    if confidence >= 72:
        recommendation = "ACCUMULATE"
        risk = "LOW"
        action = "Volume is rising, consider social update"
        reason = "Buy-side activity and liquidity look constructive."
    elif confidence >= 56:
        recommendation = "HOLD"
        risk = "MEDIUM"
        action = "Liquidity looks stable"
        reason = "Signals are mostly balanced with acceptable market health."
    elif confidence >= 40:
        recommendation = "WATCH"
        risk = "MEDIUM"
        action = "Monitor next 30 minutes"
        reason = "Mixed momentum and incomplete confirmation from recent flows."
    else:
        recommendation = "CAUTION"
        risk = "HIGH"
        action = "Avoid hype announcement now"
        reason = "Risk signals are elevated from sell pressure, warnings, or weak liquidity."

    return {
        "recommendation": recommendation,
        "confidence": confidence,
        "reason": reason,
        "risk": risk,
        "action": action,
        "last_buy_ts": safe_int(last_buy.get("time"), 0),
        "last_sell_ts": safe_int(last_sell.get("time"), 0),
        "volume_24h": volume_24h,
        "top_wallets": top_wallets,
        "liquidity_ok": liquidity_ok,
        "liquidity_total": len(liquidity_snapshots),
        "total_liquidity_usd": total_liquidity_usd,
        "holders_delta": holders_delta,
        "holders_count": LAST_HOLDERS_COUNT,
        "price_usd": safe_float(best.get("price_usd")) if best else 0.0,
        "warnings": warnings,
        "market_mood": market_ctx["market_mood"],
        "ecosystem_activity": market_ctx["ecosystem_activity"],
        "egld_price_usd": market_ctx["egld_price_usd"],
    }


def get_ai_recommendation_text(is_public: bool) -> str:
    rec = build_ai_recommendation()
    top_wallet_line = ", ".join(
        f"{short_wallet(wallet)} (${usd:,.0f})" for wallet, usd in rec["top_wallets"]
    ) or "N/A"
    warning_count = len(rec["warnings"])

    lines = [
        "🧭 *WOODY AI Recommendation*",
        "_Public-safe observation. Not financial advice._",
        "",
        f"Signal: *{rec['recommendation']}*",
        f"Confidence: *{rec['confidence']} / 100*",
        f"Signal strength: *{rec['confidence']}/100*",
        f"Momentum: *{'Building slowly' if rec['confidence'] >= 55 else 'Uncertain'}*",
        f"Volatility: *{'Medium' if rec['risk'] == 'MEDIUM' else rec['risk'].title()}*",
        f"Risk: *{rec['risk'].title()}*",
        f"Reason: _{rec['reason']}_",
        f"Suggested next action: *{rec['action']}*",
        "",
        "📌 *Inputs analyzed*",
        f"• Last BUY: *{_format_ts(rec['last_buy_ts'])}*",
        f"• Last SELL: *{_format_ts(rec['last_sell_ts'])}*",
        f"• 24h volume (est.): *${rec['volume_24h']:,.2f}*",
        f"• Top volume wallets: `{top_wallet_line}`",
        f"• Liquidity status: *{rec['liquidity_ok']}/{rec['liquidity_total']} pools readable*",
        f"• Liquidity estimate: *${rec['total_liquidity_usd']:,.2f}*",
        f"• Holder changes (pending): *{rec['holders_delta']:+d}*",
        f"• Holders count: *{rec['holders_count'] if rec['holders_count'] is not None else 'N/A'}*",
        f"• Current price estimate: *${rec['price_usd']:.10f}*" if rec['price_usd'] > 0 else "• Current price estimate: *N/A*",
        f"• EGLD market context: *${rec['egld_price_usd']:.4f}* / mood *{rec['market_mood']}*" if rec["egld_price_usd"] > 0 else f"• EGLD market context: *{rec['market_mood']}*",
        f"• Ecosystem activity: *{'detected' if rec['ecosystem_activity'] else 'low'}*",
        f"• Diagnostics warnings: *{warning_count}*",
    ]

    if (not is_public) and rec["warnings"]:
        lines.append("\n⚠️ *Warnings detail:*")
        lines.extend([f"• {w}" for w in rec["warnings"]])

    if is_public:
        lines.append("\n🔒 Admin-only internals remain hidden.")

    return "\n".join(lines)
def get_top_volume_text(limit: int = 10) -> str:
    rows: List[Tuple[str, Dict[str, float]]] = []
    for wallet, slot in TOP_VOLUME.items():
        if not is_real_wallet(wallet):
            continue
        rows.append((wallet, slot))
    rows = sorted(rows, key=lambda x: safe_float(x[1].get("total_usd")), reverse=True)[:limit]
    if not rows:
        return "🔥 *Top Volume*\n\nNot enough data yet."
    lines = []
    for idx, (wallet, slot) in enumerate(rows, start=1):
        lines.append(
            f"{idx}. `{short_wallet(wallet)}` • ${safe_float(slot.get('total_usd')):,.2f} "
            f"(B ${safe_float(slot.get('buy_usd')):,.0f} / S ${safe_float(slot.get('sell_usd')):,.0f})"
        )
    return "🔥 *Top Volume (real wallets)*\n_Filtered: tech/aggregators/pools_\n\n" + "\n".join(lines)


def get_wallet_intelligence_text(limit: int = 10) -> str:
    wallets: List[Tuple[str, Dict[str, float]]] = []
    for wallet, slot in TOP_VOLUME.items():
        if not is_real_wallet(wallet):
            continue
        wallets.append((wallet, slot))

    wallets = sorted(wallets, key=lambda x: safe_float(x[1].get("total_usd")), reverse=True)[:limit]
    if not wallets:
        return "🧠 *WOODY Wallet Intelligence*\n\nNot enough wallet activity data yet."

    recent_24h = _recent_trades(24)
    recent_wallet_stats: Dict[str, Dict[str, float]] = {}
    for entry in recent_24h:
        wallet = str(entry.get("wallet") or "")
        if not wallet or not is_real_wallet(wallet):
            continue
        slot = recent_wallet_stats.setdefault(wallet, {"buy": 0.0, "sell": 0.0, "total": 0.0, "tx": 0.0})
        usd = safe_float(entry.get("usd"))
        side = _entry_side(entry)
        if side > 0:
            slot["buy"] += usd
        elif side < 0:
            slot["sell"] += usd
        slot["total"] += usd
        slot["tx"] += 1

    last_buy_wallet = str(LAST_ALERTS.get("BUY", {}).get("wallet") or "")
    last_sell_wallet = str(LAST_ALERTS.get("SELL", {}).get("wallet") or "")

    lines: List[str] = ["🧠 *WOODY Wallet Intelligence*", "_Admin-only wallet behavior readout_", ""]
    for idx, (wallet, totals) in enumerate(wallets, start=1):
        buy_usd = safe_float(totals.get("buy_usd"))
        sell_usd = safe_float(totals.get("sell_usd"))
        total_usd = safe_float(totals.get("total_usd"))
        tx_count = safe_float(totals.get("tx_count"))

        recent = recent_wallet_stats.get(wallet, {"buy": 0.0, "sell": 0.0, "total": 0.0, "tx": 0.0})
        recent_weight = min(15, int(safe_float(recent.get("tx")) * 2))

        if total_usd < MIN_ALERT_USD and tx_count < 2:
            behavior = "New/Low Data"
            score = 45 + recent_weight
            ai_read = "limited history; wait for more confirmations."
        elif buy_usd > sell_usd * 1.35:
            behavior = "Accumulator"
            score = 72 + recent_weight
            ai_read = "wallet shows accumulation behavior."
        elif sell_usd > buy_usd * 1.35:
            behavior = "Seller"
            score = 38 + min(20, int((sell_usd / max(1.0, total_usd)) * 30))
            ai_read = "wallet favors distribution and potential exit pressure."
        else:
            behavior = "Mixed Trader"
            score = 55 + recent_weight
            ai_read = "wallet is active but direction is unclear."

        if wallet == last_buy_wallet:
            score += 4
        if wallet == last_sell_wallet:
            score -= 4

        score = max(0, min(100, int(score)))
        lines.extend([
            f"{idx}. `{short_wallet(wallet)}`",
            f"Type: *{behavior}*",
            f"Score: *{score}/100*",
            f"Volume: *${total_usd:,.2f}*",
            f"Buy/Sell: *${buy_usd:,.2f} / ${sell_usd:,.2f}*",
            f"AI Read: _{ai_read}_",
            "",
        ])

    logger.info("WALLET INTELLIGENCE GENERATED | wallets=%s", len(wallets))
    return "\n".join(lines).strip()



def _vm_query_scalar(function_name: str, args: Optional[List[str]] = None) -> Optional[bytes]:
    """Run a read-only SC query and return its first raw result."""
    payload = {"scAddress": ONEDEX_POOL_ADDRESS, "funcName": function_name, "args": args or []}
    data = post_json(f"{MVX_API}/vm-values/query", payload)
    if not _extract_vm_return_data(data):
        # Fall back to the public gateway when the API facade is unavailable.
        data = post_json("https://gateway.multiversx.com/vm-values/query", payload)
    values = _extract_vm_return_data(data)
    if not values:
        return None
    try:
        return base64.b64decode(values[0])
    except Exception:
        return None


def get_onedex_woody_pool_snapshot() -> Dict[str, Any]:
    """Read pair-specific WOODY/WEGLD reserves from OneDex view endpoints.

    OneDex keeps many pairs in one smart contract, so account ESDT balances are
    aggregate balances and must never be presented as a single pool's reserves.
    """
    pair_id = int(ONEDEX_WOODY_PAIR_ID)
    pair_arg = format(pair_id, "x")
    if len(pair_arg) % 2:
        pair_arg = "0" + pair_arg

    first_id_raw = _vm_query_scalar("getPairFirstTokenId", [pair_arg])
    second_id_raw = _vm_query_scalar("getPairSecondTokenId", [pair_arg])
    first_reserve_raw = _vm_query_scalar("getPairFirstTokenReserve", [pair_arg])
    second_reserve_raw = _vm_query_scalar("getPairSecondTokenReserve", [pair_arg])
    lp_id_raw = _vm_query_scalar("getPairLpTokenId", [pair_arg])

    if None in (first_id_raw, second_id_raw, first_reserve_raw, second_reserve_raw):
        return {"label": "WOODY/WEGLD", "ok": False, "reason": "OneDex pair view unavailable"}

    try:
        first_id = first_id_raw.decode("utf-8")
        second_id = second_id_raw.decode("utf-8")
        lp_id = lp_id_raw.decode("utf-8") if lp_id_raw else ""
        first_raw = int.from_bytes(first_reserve_raw, "big")
        second_raw = int.from_bytes(second_reserve_raw, "big")
    except Exception:
        return {"label": "WOODY/WEGLD", "ok": False, "reason": "OneDex pair view decode failed"}

    expected = {WOODY, WEGLD}
    if {first_id, second_id} != expected:
        logger.warning("OneDex pair id mismatch", extra={"pair_id": pair_id, "first": first_id, "second": second_id})
        return {"label": "WOODY/WEGLD", "ok": False, "reason": "OneDex pair id/token verification failed"}
    if lp_id and lp_id != "WOODYWEGLD-9832b2":
        return {"label": "WOODY/WEGLD", "ok": False, "reason": "OneDex LP token verification failed"}

    metadata = {WOODY: get_token_metadata(WOODY), WEGLD: get_token_metadata(WEGLD)}
    decimals = {
        WOODY: safe_int(metadata[WOODY].get("decimals"), 18),
        WEGLD: safe_int(metadata[WEGLD].get("decimals"), 18),
    }
    amounts = {
        first_id: first_raw / (10 ** decimals[first_id]),
        second_id: second_raw / (10 ** decimals[second_id]),
    }
    woody_amount = safe_float(amounts.get(WOODY))
    wegld_amount = safe_float(amounts.get(WEGLD))
    if woody_amount <= 0 or wegld_amount <= 0:
        return {"label": "WOODY/WEGLD", "ok": False, "reason": "OneDex pair reserves are empty"}

    return {
        "label": "WOODY/WEGLD",
        "ok": True,
        "woody_amount": woody_amount,
        "pair_token": WEGLD,
        "pair_symbol": "WEGLD",
        "pair_amount": wegld_amount,
        "pair_id": pair_id,
        "lp_token": lp_id or "WOODYWEGLD-9832b2",
        "reserve_source": "OneDex viewPair storage endpoints",
    }


def _get_exact_onedex_snapshot(
    pair_id: int, quote_token: str, expected_lp: str, label: str,
) -> Dict[str, Any]:
    """Read and verify a single pair from the shared OneDex contract."""
    if pair_id <= 0:
        return {"label": label, "ok": False, "reason": f"OneDex {label} pair ID not confirmed"}
    pair_arg = format(pair_id, "x")
    if len(pair_arg) % 2:
        pair_arg = "0" + pair_arg

    first_id_raw = _vm_query_scalar("getPairFirstTokenId", [pair_arg])
    second_id_raw = _vm_query_scalar("getPairSecondTokenId", [pair_arg])
    first_reserve_raw = _vm_query_scalar("getPairFirstTokenReserve", [pair_arg])
    second_reserve_raw = _vm_query_scalar("getPairSecondTokenReserve", [pair_arg])
    lp_id_raw = _vm_query_scalar("getPairLpTokenId", [pair_arg])

    if None in (first_id_raw, second_id_raw, first_reserve_raw, second_reserve_raw):
        return {"label": label, "ok": False, "reason": "OneDex pair view unavailable"}

    try:
        first_id = first_id_raw.decode("utf-8")
        second_id = second_id_raw.decode("utf-8")
        lp_id = lp_id_raw.decode("utf-8") if lp_id_raw else ""
        first_raw = int.from_bytes(first_reserve_raw, "big")
        second_raw = int.from_bytes(second_reserve_raw, "big")
    except Exception:
        return {"label": label, "ok": False, "reason": "OneDex pair view decode failed"}

    expected = {WOODY, quote_token}
    if {first_id, second_id} != expected:
        logger.warning("OneDex pair id mismatch", extra={"pair_id": pair_id, "first": first_id, "second": second_id})
        return {"label": label, "ok": False, "reason": "OneDex pair id/token verification failed"}
    if lp_id != expected_lp:
        return {"label": label, "ok": False, "reason": "OneDex LP token verification failed"}

    metadata = {WOODY: get_token_metadata(WOODY), quote_token: get_token_metadata(quote_token)}
    decimals = {
        WOODY: safe_int(metadata[WOODY].get("decimals"), 18),
        quote_token: safe_int(metadata[quote_token].get("decimals"), 18),
    }
    amounts = {
        first_id: first_raw / (10 ** decimals[first_id]),
        second_id: second_raw / (10 ** decimals[second_id]),
    }
    woody_amount = safe_float(amounts.get(WOODY))
    quote_amount = safe_float(amounts.get(quote_token))
    if woody_amount <= 0 or quote_amount <= 0:
        return {"label": label, "ok": False, "reason": "OneDex pair reserves are empty"}

    return {
        "label": label,
        "ok": True,
        "woody_amount": woody_amount,
        "pair_token": quote_token,
        "pair_symbol": quote_token.split("-", 1)[0],
        "pair_amount": quote_amount,
        "pair_id": pair_id,
        "lp_token": lp_id,
        "reserve_source": "OneDex viewPair storage endpoints",
    }



def get_onedex_woody_one_pool_snapshot() -> Dict[str, Any]:
    return _get_exact_onedex_snapshot(ONEDEX_WOODY_ONE_PAIR_ID, ONE, "WOODYONE-826f23", "WOODY/ONE")


def get_onedex_woody_bober_pool_snapshot() -> Dict[str, Any]:
    return _get_exact_onedex_snapshot(ONEDEX_WOODY_BOBER_PAIR_ID, BOBER, "WOODYBOBER-1a1703", "WOODY/BOBER")


def get_pool_snapshot(pool_address: str, label: str) -> Dict[str, Any]:
    now = time.time()
    cached = POOL_SNAPSHOT_CACHE.get(pool_address)
    if cached and now - cached[1] < POOL_SNAPSHOT_TTL_SECONDS:
        return cached[0]

    if pool_address == ONEDEX_POOL_ADDRESS:
        result = get_onedex_woody_pool_snapshot()
        result["label"] = label
        if result.get("ok"):
            pair_amount = safe_float(result.get("pair_amount"))
            egld_usd = get_egld_usd()
            result["pool_value_usd"] = pair_amount * 2 * egld_usd if egld_usd > 0 else 0.0
            result["value_reason"] = "" if egld_usd > 0 else "EGLD USD price unavailable"
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result

    data = get_json(f"{MVX_API}/accounts/{pool_address}/tokens")
    if data is None:
        reason = (
            "MultiversX API rate limit (HTTP 429)"
            if "429" in str(LAST_API_ERROR)
            else "MultiversX API unavailable / timeout"
        )
        result = {"label": label, "ok": False, "reason": reason}
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result
    if not isinstance(data, list):
        result = {"label": label, "ok": False, "reason": "unexpected API response"}
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result
    if not data:
        result = {"label": label, "ok": False, "reason": "pool has no readable balances"}
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result

    res_map: Dict[str, float] = {}
    for item in data:
        token = str(item.get("identifier") or "")
        if not token:
            continue
        res_map[token] = amount_from_raw(item.get("balance"), item.get("decimals"))

    woody_amount = find_token_amount(res_map, WOODY)
    if woody_amount <= 0:
        result = {"label": label, "ok": False, "reason": "WOODY balance not found in pool"}
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result

    pair_token = ""
    pair_amount = 0.0
    pair_hint = POOL_PAIR_HINTS.get(pool_address, "")
    if pair_hint:
        hint_upper = pair_hint.upper()
        for token_id, amount in res_map.items():
            if token_id == WOODY:
                continue
            if hint_upper in token_id.upper():
                pair_token = token_id
                pair_amount = safe_float(amount)
                break
    if not pair_token:
        for token_id, amount in sorted(res_map.items(), key=lambda x: x[1], reverse=True):
            if token_id == WOODY:
                continue
            pair_token, pair_amount = token_id, amount
            break

    if not pair_token:
        result = {"label": label, "ok": False, "reason": "pair token not found"}
        POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
        return result

    best = get_best_price()
    woody_leg_usd = 0.0
    if best:
        woody_leg_usd = woody_amount * safe_float(best.get("price_usd", 0.0))
    pair_leg_usd = token_usd_estimate(pair_token, pair_amount)

    value_candidates = [x for x in [woody_leg_usd * 2, pair_leg_usd * 2] if x > 0]
    pool_value_usd = max(value_candidates) if value_candidates else 0.0

    result = {
        "label": label,
        "ok": True,
        "woody_amount": woody_amount,
        "pair_token": pair_token,
        "pair_symbol": symbol(pair_token),
        "pair_amount": pair_amount,
        "pool_value_usd": pool_value_usd,
        "value_reason": "" if pool_value_usd > 0 else "no trusted USD route for pair token",
    }
    POOL_SNAPSHOT_CACHE[pool_address] = (result, now)
    return result


def get_configured_pool_snapshot(
    pool: Dict[str, Any],
    allow_indexer_fallback: bool = True,
) -> Dict[str, Any]:
    """Read reserves for a configured LP pair, including shared OneDex contracts."""
    label = _pool_label(pool)
    pool_address = str(pool.get("pair_address") or "").strip()
    lp_token = str(pool.get("lp_token") or "").strip()

    if not pool_address:
        return {"label": label, "ok": False, "reason": "pair address missing"}

    if lp_token == "WOODYBOBER-1a1703":
        exact_reader = get_onedex_woody_bober_pool_snapshot
        indexer_reader = get_onedex_woody_bober_public_quote
    elif lp_token == "WOODYONE-826f23":
        exact_reader = get_onedex_woody_one_pool_snapshot
        indexer_reader = get_onedex_woody_one_public_quote
    else:
        return get_pool_snapshot(pool_address, label)

    cache_key = f"{pool_address}:{lp_token}:{'indicative' if allow_indexer_fallback else 'exact'}"
    now = time.time()
    cached = POOL_SNAPSHOT_CACHE.get(cache_key)
    if cached and now - cached[1] < POOL_SNAPSHOT_TTL_SECONDS:
        return cached[0]

    snap = exact_reader()
    if not snap.get("ok"):
        if allow_indexer_fallback:
            snap = indexer_reader()
        else:
            snap = {**snap, "reason": (snap.get("reason") or "OneDex pair unavailable")
                    + "; indexer data is not allowed for this calculation"}
    snap = dict(snap)
    snap["label"] = label
    if snap.get("ok"):
        woody_price = safe_float((get_best_price() or {}).get("price_usd"))
        woody_amount = safe_float(snap.get("woody_amount"))
        snap["pool_value_usd"] = (
            2 * woody_amount * woody_price
            if woody_amount > 0 and woody_price > 0 else 0.0
        )
        snap["value_reason"] = (
            "" if snap["pool_value_usd"] > 0
            else "WOODY USD reference price unavailable"
        )
    POOL_SNAPSHOT_CACHE[cache_key] = (snap, time.time())
    if snap.get("ok") and "DexScreener" not in str(snap.get("reserve_source") or ""):
        for mode in ("exact", "indicative"):
            POOL_SNAPSHOT_CACHE[f"{pool_address}:{lp_token}:{mode}"] = POOL_SNAPSHOT_CACHE[cache_key]
    return snap


def get_active_lp_pool_snapshots() -> List[Dict[str, Any]]:
    """Read every active configured LP pair, not just unique smart contracts."""
    build_cache = DASHBOARD_BUILD_CACHE.get()
    if build_cache is not None and "active_lp" in build_cache:
        return build_cache["active_lp"]
    snapshots = [
        get_configured_pool_snapshot(pool)
        for pool in LP_POOLS
        if str(pool.get("status") or "") == "active"
    ]
    if build_cache is not None:
        build_cache["active_lp"] = snapshots
    return snapshots


def _extract_vm_return_data(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data", payload)
    if isinstance(data, dict):
        nested = data.get("data", data)
        if isinstance(nested, dict):
            ret = nested.get("returnData") or nested.get("return_data") or []
            return ret if isinstance(ret, list) else []
        if isinstance(nested, list):
            return nested
    return []


def _decode_vm_value(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    for decoder in (
        lambda x: base64.b64decode(x).decode("utf-8", errors="ignore"),
        lambda x: bytes.fromhex(x).decode("utf-8", errors="ignore"),
    ):
        try:
            decoded = decoder(raw).strip("\x00\n\r\t ")
            if decoded:
                return decoded
        except Exception:
            continue
    return raw


def discover_xexchange_lp_token_id(force_refresh: bool = False) -> str:
    global LP_TOKEN_CACHE
    if XEXCHANGE_LP_TOKEN_ID:
        return XEXCHANGE_LP_TOKEN_ID
    now = time.time()
    if LP_TOKEN_CACHE and not force_refresh and now - LP_TOKEN_CACHE[1] < 3600:
        return LP_TOKEN_CACHE[0]

    for function_name in ("getLpTokenIdentifier", "getLpTokenId", "getLpTokenID"):
        payload = {"scAddress": XEXCHANGE_POOL_ADDRESS, "funcName": function_name, "args": []}
        data = post_json(f"{MVX_API}/vm-values/query", payload)
        for item in _extract_vm_return_data(data):
            decoded = _decode_vm_value(item)
            if "-" in decoded and len(decoded) >= 5:
                LP_TOKEN_CACHE = (decoded, now)
                logger.info("LP token discovered from %s: %s", function_name, decoded)
                return decoded

    LP_TOKEN_CACHE = ("", now)
    return ""


def get_token_metadata(token_id: str) -> Dict[str, Any]:
    if not token_id:
        return {}
    data = get_json(f"{MVX_API}/tokens/{token_id}")
    return data if isinstance(data, dict) else {}


def _raw_int_from_token_amount(value: Any) -> int:
    """Return an integer raw token amount from raw MultiversX API values."""
    raw = str(value or "0").strip()
    if not raw:
        return 0
    try:
        return int(raw)
    except Exception:
        try:
            return int(Decimal(raw))
        except Exception:
            return 0


def _token_amount_to_raw(value: Any, decimals: int) -> int:
    """Convert either raw integer or already-decoded token amounts to raw units."""
    raw = str(value or "0").strip().replace(",", "")
    if not raw:
        return 0
    if "." not in raw and "e" not in raw.lower():
        return _raw_int_from_token_amount(raw)
    try:
        return int((Decimal(raw) * (Decimal(10) ** int(decimals))).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        return 0


def _lp_account_balance_raw(account: Dict[str, Any]) -> int:
    for key in ("rawBalance", "balance", "value"):
        if key in account:
            amount = _raw_int_from_token_amount(account.get(key))
            if amount > 0:
                return amount
    return 0


def get_lp_total_supply_raw_and_decimals(lp_token_id: str) -> Tuple[int, int]:
    """Use exact ESDT issuance counters; API supply is rounded to whole tokens.

    MultiversX /tokens/{id} exposes minted, burnt and initialMinted as
    integer raw units, while supply/circulatingSupply can be truncated.
    Never use the rounded supply for holder-balance reconciliation.
    """
    data = get_token_metadata(lp_token_id)
    decimals = safe_int(data.get("decimals", 18), 18)
    counters = ("minted", "burnt", "initialMinted")
    if all(data.get(k) is not None for k in counters):
        try:
            minted = int(str(data["minted"]))
            burnt = int(str(data["burnt"]))
            initial = int(str(data["initialMinted"]))
            exact = minted + initial - burnt
            if minted >= 0 and burnt >= 0 and initial >= 0 and exact > 0:
                return exact, decimals
        except (ValueError, TypeError):
            pass
    supply = data.get("supply") or data.get("totalSupply") or data.get("circulatingSupply") or "0"
    return _token_amount_to_raw(supply, decimals), decimals


def _correct_lp_supply_raw(total_supply_raw: int, lp_decimals: int, balances_raw: List[int], lp_token_id: str) -> int:
    """Retain raw supply; never inflate it to bypass an ownership mismatch."""
    return total_supply_raw


def _lp_sanity_ok(holders: List[Dict[str, Any]], expected_total_egld: float, label: str, tolerance_pct: float = 0.5) -> bool:
    expected = safe_float(expected_total_egld)
    if expected <= 0:
        return True
    actual = sum(safe_float(h.get("estimated_egld")) for h in holders)
    # Paginated API calls can be intentionally limited in tests or by config.
    # Only fail closed when the collected holders overvalue the pool or when
    # they are close enough to complete that a meaningful reconciliation is possible.
    if actual < expected * 0.95:
        logger.warning("LP valuation sanity check skipped for partial holder coverage | %s holder_sum=%.12f pool_value=%.12f", label, actual, expected)
        return True
    diff = abs(actual - expected)
    tolerance = max(0.0001, expected * tolerance_pct / 100)
    if diff > tolerance:
        logger.error("LP valuation sanity check failed | %s holder_sum=%.12f pool_value=%.12f diff=%.12f tolerance=%.12f", label, actual, expected, diff, tolerance)
        return False
    return True

def get_lp_total_supply_and_decimals(lp_token_id: str) -> Tuple[float, int]:
    supply_raw, decimals = get_lp_total_supply_raw_and_decimals(lp_token_id)
    return amount_from_raw(supply_raw, decimals), decimals


def get_xexchange_pool_value_egld() -> float:
    snap = get_pool_snapshot(XEXCHANGE_POOL_ADDRESS, "xExchange WOODY/EGLD")
    if not snap.get("ok"):
        return 0.0
    pair_token = str(snap.get("pair_token") or "")
    pair_amount = safe_float(snap.get("pair_amount"))
    if pair_amount <= 0:
        return 0.0
    if pair_token == WEGLD or symbol(pair_token).upper() in {"EGLD", "WEGLD"}:
        return pair_amount * 2
    egld_usd = get_egld_usd()
    pool_usd = safe_float(snap.get("pool_value_usd"))
    return (pool_usd / egld_usd) if egld_usd > 0 and pool_usd > 0 else 0.0


def fetch_lp_holders(limit_pages: int = LP_HOLDERS_MAX_PAGES) -> Dict[str, Any]:
    lp_token_id = discover_xexchange_lp_token_id()
    if not lp_token_id:
        return {"ok": False, "reason": "LP token id unavailable. Set XEXCHANGE_LP_TOKEN_ID or check VM query access."}

    total_supply_raw, lp_decimals = get_lp_total_supply_raw_and_decimals(lp_token_id)
    pool_value_egld = get_xexchange_pool_value_egld()
    if total_supply_raw <= 0 or pool_value_egld <= 0:
        return {"ok": False, "reason": "LP supply or verified pool value unavailable", "lp_token_id": lp_token_id}
    accounts: List[Dict[str, Any]] = []
    complete = False

    for page in range(max(1, limit_pages)):
        params = {"from": page * LP_HOLDERS_PAGE_SIZE, "size": LP_HOLDERS_PAGE_SIZE}
        data = get_json(f"{MVX_API}/tokens/{lp_token_id}/accounts", params=params)
        if not isinstance(data, list):
            return {"ok": False, "reason": "LP holders API unavailable / unexpected response", "lp_token_id": lp_token_id}
        if not data:
            complete = True
            break
        for item in data:
            address = str(item.get("address") or item.get("owner") or "")
            balance_raw = _lp_account_balance_raw(item)
            if not address or balance_raw <= 0:
                continue
            accounts.append({"wallet": address, "balance_raw": balance_raw})
        if len(data) < LP_HOLDERS_PAGE_SIZE:
            complete = True
            break

    if not complete:
        return {"ok": False, "reason": "LP holder pagination limit reached; increase LP_HOLDERS_MAX_PAGES", "lp_token_id": lp_token_id}

    addresses = [str(a.get("wallet") or "") for a in accounts]
    if len(addresses) != len(set(addresses)):
        return {"ok": False, "lp_token_id": lp_token_id,
                "reason": "Duplicate LP holder addresses in API pagination"}

    total_supply_raw = _correct_lp_supply_raw(total_supply_raw, lp_decimals, [safe_int(a.get("balance_raw")) for a in accounts], lp_token_id)
    total_supply = amount_from_raw(total_supply_raw, lp_decimals)
    holders: List[Dict[str, Any]] = []
    all_estimated: List[Dict[str, Any]] = []
    for account in accounts:
        balance_raw = safe_int(account.get("balance_raw"))
        lp_amount = amount_from_raw(balance_raw, lp_decimals)
        estimated_egld = (balance_raw / total_supply_raw * pool_value_egld) if total_supply_raw > 0 and pool_value_egld > 0 else 0.0
        row = {"wallet": account.get("wallet"), "lp_amount": lp_amount, "estimated_egld": estimated_egld}
        all_estimated.append(row)
        if not is_technical_address(str(account.get("wallet"))) and lp_amount > 0:
            holders.append(row)

    if not _lp_sanity_ok(all_estimated, pool_value_egld, f"xExchange {lp_token_id}"):
        return {"ok": False, "reason": "LP valuation sanity check failed; refusing to publish incorrect values", "lp_token_id": lp_token_id}

    holders.sort(key=lambda x: safe_float(x.get("lp_amount")), reverse=True)
    return {
        "ok": True,
        "lp_token_id": lp_token_id,
        "total_supply": total_supply,
        "total_supply_raw": str(total_supply_raw),
        "lp_decimals": lp_decimals,
        "pool_value_egld": pool_value_egld,
        "holders": holders,
    }



def _pool_label(pool: Dict[str, Any]) -> str:
    return f"{pool.get('dex', '?')} {pool.get('name', '?')}"


def discover_pool_lp_token(pool: Dict[str, Any], force_refresh: bool = False) -> str:
    configured = str(pool.get("lp_token") or "").strip()
    if configured:
        return configured
    pair_address = str(pool.get("pair_address") or "").strip()
    if not pair_address:
        return ""
    cache_key = f"lp_token:{pair_address}"
    now = time.time()
    cached = PRICE_CACHE.get(cache_key)
    if cached and not force_refresh and now - cached[1] < 3600:
        return str(cached[0] or "")

    for function_name in ("getLpTokenIdentifier", "getLpTokenId", "getLpTokenID", "getLpTokenIdentifierView"):
        payload = {"scAddress": pair_address, "funcName": function_name, "args": []}
        data = post_json(f"{MVX_API}/vm-values/query", payload)
        for item in _extract_vm_return_data(data):
            decoded = _decode_vm_value(item)
            if "-" in decoded and decoded != WOODY:
                PRICE_CACHE[cache_key] = (decoded, now)
                return decoded

    # Reserve balances are not proof of LP ownership. A pool's token holdings
    # may contain WOODY or another WOODY-named asset; never guess an LP ID.
    # Only explicit configuration or a verified contract view can identify LP.
    PRICE_CACHE[cache_key] = ("", now)
    return ""


def get_pool_tvl_egld(pool: Dict[str, Any]) -> Dict[str, Any]:
    pair_address = str(pool.get("pair_address") or "").strip()
    if not pair_address:
        return {"ok": False, "pool_value_egld": 0.0, "reason": "pair address missing"}
    snap = get_configured_pool_snapshot(pool, allow_indexer_fallback=False)
    if not snap.get("ok"):
        return {"ok": False, "pool_value_egld": 0.0, "reason": snap.get("reason", "Pool unavailable / error")}
    pair_token = str(snap.get("pair_token") or "")
    pair_amount = safe_float(snap.get("pair_amount"))
    if pair_amount > 0 and (pair_token == WEGLD or symbol(pair_token).upper() in {"EGLD", "WEGLD"}):
        return {**snap, "pool_value_egld": pair_amount * 2}
    egld_usd = get_egld_usd()
    pool_usd = safe_float(snap.get("pool_value_usd"))
    return {**snap, "pool_value_egld": (pool_usd / egld_usd) if egld_usd > 0 and pool_usd > 0 else 0.0}


def get_lp_holders(pool: Dict[str, Any], limit_pages: int = LP_HOLDERS_MAX_PAGES, require_tvl: bool = True) -> Dict[str, Any]:
    if str(pool.get("status")) != "active":
        return {"ok": False, "excluded": True, "reason": pool.get("reason", "not verified")}
    lp_token_id = discover_pool_lp_token(pool)
    if not lp_token_id:
        return {"ok": False, "reason": "LP token missing"}
    total_supply_raw, lp_decimals = get_lp_total_supply_raw_and_decimals(lp_token_id)
    tvl = get_pool_tvl_egld(pool) if require_tvl else {"ok": True, "pool_value_egld": 0.0}
    pool_value_egld = safe_float(tvl.get("pool_value_egld"))
    if total_supply_raw <= 0 or (require_tvl and (not tvl.get("ok") or pool_value_egld <= 0)):
        return {"ok": False, "lp_token_id": lp_token_id, "reason": str(tvl.get("reason") or "LP supply or verified pool value unavailable")}
    accounts: List[Dict[str, Any]] = []
    complete = False
    for page in range(max(1, limit_pages)):
        params = {"from": page * LP_HOLDERS_PAGE_SIZE, "size": LP_HOLDERS_PAGE_SIZE}
        data = get_json(f"{MVX_API}/tokens/{lp_token_id}/accounts", params=params)
        if not isinstance(data, list):
            return {"ok": False, "lp_token_id": lp_token_id, "reason": "LP holders API unavailable / unexpected response"}
        if not data:
            complete = True
            break
        for item in data:
            address = str(item.get("address") or item.get("owner") or "")
            balance_raw = _lp_account_balance_raw(item)
            if not address or balance_raw <= 0:
                continue
            accounts.append({"wallet": address, "balance_raw": balance_raw})
        if len(data) < LP_HOLDERS_PAGE_SIZE:
            complete = True
            break

    if not complete:
        return {"ok": False, "lp_token_id": lp_token_id, "reason": "LP holder pagination limit reached; increase LP_HOLDERS_MAX_PAGES"}

    addresses = [str(a.get("wallet") or "") for a in accounts]
    if len(addresses) != len(set(addresses)):
        return {"ok": False, "lp_token_id": lp_token_id,
                "reason": "Duplicate LP holder addresses in API pagination"}

    total_supply_raw = _correct_lp_supply_raw(total_supply_raw, lp_decimals, [safe_int(a.get("balance_raw")) for a in accounts], lp_token_id)
    if sum(safe_int(a.get("balance_raw")) for a in accounts) > total_supply_raw:
        return {"ok": False, "lp_token_id": lp_token_id, "reason": "LP balances exceed total LP supply"}
    holders: List[Dict[str, Any]] = []
    all_estimated: List[Dict[str, Any]] = []
    for account in accounts:
        address = str(account.get("wallet") or "")
        balance_raw = safe_int(account.get("balance_raw"))
        lp_amount = amount_from_raw(balance_raw, lp_decimals)
        estimated_egld = (balance_raw / total_supply_raw * pool_value_egld) if total_supply_raw > 0 and pool_value_egld > 0 else 0.0
        row = {"wallet": address, "lp_amount": lp_amount, "balance_raw": str(balance_raw), "estimated_egld": estimated_egld}
        all_estimated.append(row)
        if not is_real_wallet(address) or (require_tvl and estimated_egld <= GLOBAL_LP_DUST_EGLD):
            continue
        holders.append(row)

    if require_tvl and not _lp_sanity_ok(all_estimated, pool_value_egld, _pool_label(pool)):
        return {"ok": False, "lp_token_id": lp_token_id, "reason": "LP valuation sanity check failed; refusing to publish incorrect values"}

    return {"ok": True, "lp_token_id": lp_token_id, "total_supply_raw": str(total_supply_raw), "lp_decimals": lp_decimals, "pool_value_egld": pool_value_egld, "holders": holders, "pool_ok": bool(tvl.get("ok")), "pool_reason": tvl.get("reason", "")}


def build_global_snapshot() -> Dict[str, Any]:
    wallets: Dict[str, Dict[str, Any]] = {}
    pools: List[Dict[str, Any]] = []
    for pool in LP_POOLS:
        label = _pool_label(pool)
        if str(pool.get("status")) != "active":
            pools.append({**pool, "label": label, "status_text": str(pool.get("status")), "ok": False})
            continue
        result = get_lp_holders(pool)
        status_text = "LP token found" if result.get("lp_token_id") else "LP token missing"
        if not result.get("ok"):
            pools.append({**pool, "label": label, "status_text": status_text, "ok": False, "reason": result.get("reason", "Pool unavailable / error")})
            continue
        pools.append({**pool, "label": label, "lp_token": result.get("lp_token_id"), "status_text": status_text, "ok": True, "pool_value_egld": result.get("pool_value_egld"), "holder_count": len(result.get("holders", [])), "reason": result.get("pool_reason", "")})
        for holder in result.get("holders", []):
            wallet = str(holder.get("wallet") or "")
            bucket = wallets.setdefault(wallet, {"wallet": wallet, "total_egld": 0.0, "total_lp": 0.0, "pools": []})
            bucket["total_egld"] += safe_float(holder.get("estimated_egld"))
            bucket["total_lp"] += safe_float(holder.get("lp_amount"))
            bucket["pools"].append(label)
    rows = sorted(wallets.values(), key=lambda x: safe_float(x.get("total_egld")), reverse=True)
    total = sum(safe_float(r.get("total_egld")) for r in rows)
    for row in rows:
        row["share_pct"] = safe_float(row.get("total_egld")) / total * 100 if total > 0 else 0.0
    complete = all(p.get("ok") for p in pools if p.get("status") == "active")
    return {"pools": pools, "rows": rows, "total_eligible_egld": total, "eligible_wallets": len(rows), "complete": complete}


def get_verified_quote_usd(token_id: str, egld_usd: float) -> Dict[str, Any]:
    """Price a quote token from its exact MultiversX token metadata.

    API prices are indicative unless an independent freshness/liquidity
    attestation is available. Record provenance so reports can distinguish
    estimates from verified financial inputs.
    """
    from math import isfinite
    if token_id == WEGLD and isfinite(egld_usd) and egld_usd > 0:
        return {"ok": True, "price_usd": egld_usd, "source": "EGLD USD feed",
                "confidence": "feed"}
    if not token_id:
        return {"ok": False, "reason": "missing quote token"}
    metadata = get_token_metadata(token_id)
    try:
        value = float(metadata.get("price") or 0)
    except (ValueError, TypeError, OverflowError):
        value = 0.0
    if (isfinite(value) and value > 0 and
            str(metadata.get("identifier") or "") == token_id):
        return {"ok": True, "price_usd": value,
                "source": f"MultiversX token metadata: {token_id}",
                "confidence": "indicative"}
    return {"ok": False, "reason": f"USD quote unavailable for exact token {token_id}"}


def audit_global_lp_configuration() -> Dict[str, Any]:
    """Read-only preflight: report missing inputs before any reward snapshot."""
    rows = []
    for pool in LP_POOLS:
        status = str(pool.get("status") or "")
        if status == "excluded":
            rows.append({"pool": _pool_label(pool), "status": "excluded", "issues": []})
            continue
        issues = []
        if status != "active":
            issues.append("pool is not verified active")
        if not str(pool.get("lp_token") or ""):
            issues.append("LP token ID missing")
        if not str(pool.get("quote_token") or ""):
            issues.append("exact quote token ID missing")
        if not str(pool.get("pair_address") or ""):
            issues.append("pair contract address missing")
        if str(pool.get("lp_token") or "") == "WOODYONE-826f23" and safe_int(pool.get("pair_id")) <= 0:
            issues.append("OneDex numeric pair ID unverified")
        rows.append({"pool": _pool_label(pool), "status": "ready_for_live_validation" if not issues else "blocked",
                     "issues": issues})
    return {"configuration_ready": all(row["status"] != "blocked" for row in rows),
            "pools": rows, "snapshot_file": data_path("data/lp_usd_snapshots.json"),
            "data_directory": data_path("data")}


def build_global_usd_valuation() -> Dict[str, Any]:
    """Independent reserve-based USD valuation; fail closed for missing inputs.

    Never infer a quote token price from an unrelated WOODY pool or add
    different LP token denominations together.
    """
    now = datetime.now(timezone.utc).isoformat()
    egld_usd = get_egld_usd()
    best = get_best_price() or {}
    woody_usd = safe_float(best.get("price_usd"))
    wallets: Dict[str, Dict[str, Any]] = {}
    pools: List[Dict[str, Any]] = []
    complete = True
    prices_indicative = False
    for pool in LP_POOLS:
        label = _pool_label(pool)
        pool_status = str(pool.get("status") or "")
        if pool_status != "active":
            if pool_status != "excluded":
                complete = False
            pools.append({"label": label, "status": "excluded" if pool_status == "excluded" else "unverified",
                          "reason": pool.get("reason", "Pool not verified")})
            continue
        if not str(pool.get("quote_token") or ""):
            complete = False
            pools.append({"label": label, "status": "unverified",
                          "reason": "Active pool missing exact quote token identifier"})
            continue
        result = get_lp_holders(pool, require_tvl=False)
        is_onedex_woody_one = str(pool.get("lp_token") or "") == "WOODYONE-826f23"
        # Dispatch by configured LP pair: OneDex shares a contract across pairs.
        snap = get_configured_pool_snapshot(pool)
        quote_token = str(snap.get("pair_token") or "")
        expected_quote = str(pool.get("quote_token") or "")
        if expected_quote and quote_token != expected_quote:
            complete = False
            pools.append({"label": label, "status": "unverified", "quote_token": quote_token,
                          "reason": "Pool quote token does not match configured token identifier"})
            continue
        quote_symbol = symbol(quote_token).upper() if quote_token else ""
        woody_reserve = safe_float(snap.get("woody_amount"))
        quote_reserve = safe_float(snap.get("pair_amount"))
        quote_price = get_verified_quote_usd(quote_token, egld_usd)
        # Use an independently priced quote asset only when its source is a
        # real price feed (currently EGLD). Token metadata can lag or be stale;
        # for every other pair, infer the quote price from this exact pool's
        # reserves and the WOODY USD reference. This keeps each pool's two
        # sides internally consistent and avoids pricing ONE/MEX/etc. from
        # unrelated markets. Reserve-derived prices remain indicative and are
        # excluded from monthly reward snapshots.
        if ((is_onedex_woody_one or quote_price.get("confidence") != "feed")
                and woody_usd > 0 and woody_reserve > 0 and quote_reserve > 0):
            implied_quote_usd = woody_reserve * woody_usd / quote_reserve
            quote_price = {
                "ok": implied_quote_usd > 0,
                "price_usd": implied_quote_usd,
                "source": f"Exact {label} reserve ratio × WOODY USD reference",
                "confidence": "indicative",
            }
        quote_usd = safe_float(quote_price.get("price_usd")) if quote_price.get("ok") else 0.0
        if quote_price.get("confidence") == "indicative":
            prices_indicative = True
        # Do not assume stablecoin parity; quote values above use a feed or the exact pool ratio.
        pool_usd = woody_reserve * woody_usd + quote_reserve * quote_usd
        if (not result.get("ok") or not snap.get("ok") or woody_usd <= 0
                or quote_usd <= 0 or woody_reserve <= 0 or quote_reserve <= 0
                or safe_int(result.get("total_supply_raw")) <= 0):
            complete = False
            pools.append({"label": label, "status": "unverified",
                          "quote_token": quote_token,
                          "reason": result.get("reason") or quote_price.get("reason") or "Quote USD price or reserves unavailable"})
            continue
        # Derive ownership from exact raw LP balances and raw supply.
        # Do not reuse the EGLD valuation as an ownership proxy.
        supply_raw = safe_int(result.get("total_supply_raw"))
        if supply_raw <= 0:
            complete = False
            pools.append({"label": label, "status": "unverified", "reason": "LP supply unavailable"})
            continue
        for holder in result.get("holders", []):
            wallet = str(holder.get("wallet") or "")
            if not wallet:
                continue
            fraction = safe_int(holder.get("balance_raw")) / supply_raw
            if not 0 < fraction <= 1:
                complete = False
                continue
            value = pool_usd * fraction
            entry = wallets.setdefault(wallet, {"wallet": wallet, "estimated_usd": 0.0, "pools": []})
            entry["estimated_usd"] += value
            entry["pools"].append({"pool": label, "estimated_usd": value})
        pools.append({"label": label, "status": "verified", "lp_token_id": result.get("lp_token_id"), "pool_value_usd": pool_usd,
                      "woody_reserve": woody_reserve, "woody_usd": woody_usd,
                      "quote_token": quote_token, "quote_reserve": quote_reserve,
                      "quote_usd": quote_usd, "quote_price_source": quote_price.get("source"),
                      "quote_price_confidence": quote_price.get("confidence"),
                      "reserve_source": snap.get("reserve_source", "MultiversX reserve query"),
                      "source": best.get("source", "unknown")})
    rows = sorted(wallets.values(), key=lambda row: row["estimated_usd"], reverse=True)
    total = sum(row["estimated_usd"] for row in rows)
    for row in rows:
        row["share_pct"] = row["estimated_usd"] / total * 100 if total > 0 else 0.0
    return {"created_at": now, "valuation_complete": complete and bool(rows),
            "indicative_only": prices_indicative,
            "reward_valuation_model": "woody_reserve_ratio_estimate_v1",
            "total_eligible_usd": total, "holders": rows, "pools": pools,
            "pricing": {"egld_usd": egld_usd, "woody_usd": woody_usd,
                        "woody_source": best.get("source", "unavailable")}}


def save_global_usd_snapshot(force: bool = False,
                             snapshot_time: Optional[datetime] = None) -> Dict[str, Any]:
    """Serialize manual and scheduled saves in the existing worker."""
    with LP_REWARD_SNAPSHOT_LOCK:
        return _save_global_usd_snapshot(force, snapshot_time)


def _save_global_usd_snapshot(force: bool, snapshot_time: Optional[datetime]) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    dt = snapshot_time or now
    if dt.tzinfo is None:
        return {"ok": False, "reason": "snapshot time must be timezone-aware UTC"}
    dt = dt.astimezone(timezone.utc)
    if dt.astimezone(ZoneInfo("Europe/Berlin")).date() != now.astimezone(ZoneInfo("Europe/Berlin")).date():
        return {"ok": False, "reason": "historical or future snapshots cannot use live balances"}
    # All campaign checkpoints are based on Europe/Berlin calendar dates.
    # Otherwise a UTC timestamp after German midnight can be written into
    # the wrong month (or a 23:xx UTC run can use the previous checkpoint).
    berlin_dt = dt.astimezone(ZoneInfo("Europe/Berlin"))
    date_key = berlin_dt.strftime("%Y-%m-%d")
    if not force and not is_lp_snapshot_day(berlin_dt):
        return {"ok": False, "reason": "not a scheduled snapshot day"}
    if not is_lp_snapshot_day(berlin_dt):
        return {"ok": False, "reason": "manual off-schedule valuations cannot be monthly reward checkpoints"}
    last_day = calendar.monthrange(berlin_dt.year, berlin_dt.month)[1]
    if berlin_dt.day == last_day and berlin_dt.hour < 23:
        # A 01:00 month-end capture would be almost a full day stale by payout.
        # This rule also applies to force=True; never finalize early.
        return {"ok": False, "reason": "month-end snapshot scheduled at 23:00-23:59 Europe/Berlin"}
    path = "data/lp_usd_snapshots.json"
    store = read_json_file(path, {"snapshots": []})
    if not isinstance(store, dict) or not isinstance(store.get("snapshots"), list):
        return {"ok": False, "reason": "invalid USD snapshot store"}
    same_day = [x for x in store["snapshots"] if isinstance(x, dict) and x.get("date") == date_key]
    if same_day:
        if len(same_day) != 1 or not is_valid_global_usd_snapshot(same_day[0]):
            return {"ok": False, "reason": "existing checkpoint needs review; it was not overwritten",
                    "date": date_key}
        return {"ok": True, "skipped": True, "date": date_key}
    data = build_global_usd_valuation()
    covered = reward_pool_coverage(data.get("pools"), require_token_ids=True)
    missing = sorted(REWARD_LP_POOLS.keys() - covered)
    if missing or not is_valid_global_usd_snapshot(data):
        return {"ok": False, "reason": "some pool prices, LP holders or USD totals are unverified",
                "date": date_key, "missing_pools": missing, "pools": data.get("pools", [])}
    if datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Berlin")).date() != berlin_dt.date():
        return {"ok": False, "reason": "snapshot collection crossed Berlin midnight", "date": date_key}
    data["date"] = date_key
    data["scheduled_checkpoint"] = is_lp_snapshot_day(berlin_dt)
    if not data["scheduled_checkpoint"]:
        return {"ok": False, "reason": "manual off-schedule valuations cannot be stored as monthly reward checkpoints"}
    store["snapshots"].append(data)
    store["snapshots"] = sorted(store["snapshots"],
                                key=lambda x: str(x.get("date", "")))[-120:]
    if not write_json_file(path, store):
        return {"ok": False, "reason": "persistent USD snapshot write failed"}
    return {"ok": True, "snapshot": data}


def _load_daily_lp_snapshot_store() -> Dict[str, Any]:
    """Fail closed on storage errors; do not overwrite unreadable LP history."""
    try:
        with open(data_path(LP_DAILY_SNAPSHOT_FILE), encoding="utf-8") as file:
            store = json.load(file)
    except FileNotFoundError:
        return {"snapshots": []}
    if (not isinstance(store, dict) or not isinstance(store.get("snapshots"), list)
            or any(not isinstance(s, dict) or not isinstance(s.get("date"), str)
                   for s in store["snapshots"])):
        raise ValueError("invalid daily LP snapshot store")
    return store


def save_daily_lp_snapshot() -> Dict[str, Any]:
    """Record an independent 6/6 checkpoint on the existing worker, at most once per Berlin day."""
    # Also serialize against monthly snapshots so the two jobs don't compete
    # for the same provider capacity. Neither job writes the other's file.
    with LP_REWARD_SNAPSHOT_LOCK:
        berlin = ZoneInfo("Europe/Berlin")
        now = datetime.now(timezone.utc).astimezone(berlin)
        if now.hour != 23:
            return {"ok": True, "skipped": True, "reason": "outside the daily Berlin window"}
        date = now.date().isoformat()
        try:
            store = _load_daily_lp_snapshot_store()
        except (OSError, ValueError):
            return {"ok": False, "date": date, "reason": "daily LP snapshot store unreadable"}
        saved = [record for record in store["snapshots"] if record["date"] == date]
        if saved:
            valid = (len(saved) == 1 and saved[0].get("snapshot_kind") == "daily_tracking"
                     and is_valid_global_usd_snapshot(saved[0])
                     and reward_pool_coverage(saved[0].get("pools"), require_token_ids=True)
                     == REWARD_LP_POOLS.keys())
            return ({"ok": True, "skipped": True, "date": date} if valid else
                    {"ok": False, "date": date, "reason": "existing daily snapshot needs review"})
        result = build_global_usd_valuation()
        matched = reward_pool_coverage(result.get("pools"), require_token_ids=True)
        if matched != REWARD_LP_POOLS.keys() or not is_valid_global_usd_snapshot(result):
            return {"ok": False, "date": date, "reason": "daily snapshot requires all six verified pools",
                    "missing_pools": sorted(REWARD_LP_POOLS.keys() - matched)}
        if datetime.now(timezone.utc).astimezone(berlin).date() != now.date():
            return {"ok": False, "date": date, "reason": "daily LP collection crossed Berlin midnight"}
        entry = {**result, "date": date, "snapshot_kind": "daily_tracking", "scheduled_checkpoint": False}
        store["snapshots"] = sorted([*store["snapshots"], entry], key=lambda s: s["date"])[-120:]
        if not write_json_file(LP_DAILY_SNAPSHOT_FILE, store):
            return {"ok": False, "date": date, "reason": "persistent daily LP snapshot write failed"}
        return {"ok": True, "snapshot": entry, "date": date}


def get_daily_lp_snapshots_text() -> str:
    lines = ["📸 *WOODY Daily LP Snapshots*",
             "_23:10 Europe/Berlin · 23:45 retry · all six pools required._",
             "_Tracking only. Monthly reward eligibility is unchanged._", ""]
    try:
        snapshots = _load_daily_lp_snapshot_store()["snapshots"]
    except (OSError, ValueError):
        return "\n".join(lines + ["Daily snapshot history unavailable."])
    if not snapshots:
        return "\n".join(lines + ["No complete daily snapshots saved yet."])
    for snap in sorted(snapshots, key=lambda row: row["date"], reverse=True)[:14]:
        pools = reward_pool_coverage(snap.get("pools"), require_token_ids=True)
        label = f"{len(pools)}/{len(REWARD_LP_POOLS)} pools"
        if len(pools) == len(REWARD_LP_POOLS) and is_valid_global_usd_snapshot(snap):
            label += f" · {fmt_usd(snap.get('total_eligible_usd'))} · {len(snap.get('holders', []))} wallets"
        else:
            label += " · incomplete"
        lines.append(f"• {snap['date']}: {label}")
    return "\n".join(lines)


def _load_christmas_final() -> Optional[Dict[str, Any]]:
    try:
        with open(data_path(LP_CHRISTMAS_FINAL_FILE), encoding="utf-8") as file:
            item = json.load(file)
    except FileNotFoundError:
        return None
    if (not isinstance(item, dict) or item.get("snapshot_kind") != "christmas_final_tracking"
            or item.get("scheduled_for_utc") != LP_CHRISTMAS_CUTOFF.isoformat()
            or reward_pool_coverage(item.get("pools"), require_token_ids=True) != REWARD_LP_POOLS.keys()
            or not is_valid_global_usd_snapshot(item)):
        raise ValueError("invalid Christmas LP snapshot")
    return item


def save_christmas_lp_final() -> Dict[str, Any]:
    """Take a distinct read-only on-chain observation; do not resample later."""
    with LP_REWARD_SNAPSHOT_LOCK:
        started = datetime.now(timezone.utc)
        try:
            if _load_christmas_final() is not None:
                return {"ok": True, "skipped": True}
        except (OSError, ValueError):
            return {"ok": False, "reason": "Christmas snapshot file needs review"}
        delay = (started - LP_CHRISTMAS_CUTOFF).total_seconds()
        if not 0 <= delay <= LP_CHRISTMAS_START_GRACE:
            return {"ok": False, "reason": "outside Christmas cutoff window"}
        data = build_global_usd_valuation()
        matched = reward_pool_coverage(data.get("pools"), require_token_ids=True)
        if matched != REWARD_LP_POOLS.keys() or not is_valid_global_usd_snapshot(data):
            return {"ok": False, "reason": "Christmas snapshot requires all six verified pools",
                    "missing_pools": sorted(REWARD_LP_POOLS.keys() - matched)}
        entry = {**data, "date": "2026-12-25", "snapshot_kind": "christmas_final_tracking",
                 "scheduled_checkpoint": False, "scheduled_for_utc": LP_CHRISTMAS_CUTOFF.isoformat(),
                 "capture_started_at_utc": started.isoformat(),
                 "capture_completed_at_utc": datetime.now(timezone.utc).isoformat()}
        if not write_json_file(LP_CHRISTMAS_FINAL_FILE, entry):
            return {"ok": False, "reason": "persistent Christmas LP snapshot write failed"}
        return {"ok": True, "snapshot": entry}


def get_christmas_lp_final_text() -> str:
    title = "🎄 *WOODY Christmas LP Snapshot*"
    try:
        snapshot = _load_christmas_final()
    except (OSError, ValueError):
        return f"{title}\nSnapshot unavailable for review."
    if snapshot is None:
        return f"{title}\nNo verified final snapshot saved. Scheduled: 25 Dec 19:00 UTC."
    return (f"{title}\nFinal observation: 25 Dec 19:00 UTC · 6/6 pools.\n"
            f"Eligible LP value before campaign exclusions: {fmt_usd(snapshot.get('total_eligible_usd'))}.\n"
            "This is a liquidity observation, not a reward or payout list.")


def format_snapshot_report(snapshot: Optional[Dict[str, Any]] = None, limit: int = 20) -> str:
    data = snapshot or build_global_snapshot()
    active_count = sum(1 for p in data.get("pools", []) if p.get("status") == "active")
    egld_usd = get_egld_usd()
    total_egld = safe_float(data.get("total_eligible_egld"))
    lines = [
        "📸 *WOODY Global LP Snapshot*",
        "",
        "*Total Eligible Liquidity:*",
        fmt_egld(total_egld),
        f"≈ {fmt_usd(total_egld * egld_usd)}",
        "",
        "*Eligible Wallets:*",
        str(safe_int(data.get("eligible_wallets"))),
        "",
        "*Pools Included:*",
        str(active_count),
        "",
        "🏆 *Top LP Providers:*",
        "",
    ]
    rows = data.get("rows", [])[:limit]
    if not rows:
        lines.append("No eligible LP wallets found.")
    for idx, row in enumerate(rows, start=1):
        value_egld = safe_float(row.get("total_egld"))
        lines.extend([
            f"{rank_emoji(idx)} *Wallet*",
            f"`{short_wallet(str(row.get('wallet')))}`",
            "",
            "LP Tokens:",
            f"*{fmt_lp(row.get('total_lp'))}*",
            "",
            "Pool Share:",
            f"*{fmt_pct(row.get('share_pct'))}*",
            "",
            "Estimated Value:",
            f"*{fmt_egld(value_egld)}*",
            f"≈ *{fmt_usd(value_egld * egld_usd)}*",
            "",
        ])
    errors = [p for p in data.get("pools", []) if not p.get("ok") and p.get("status") == "active"]
    if errors:
        lines.extend(["", "⚠️ *Pool unavailable / error:*"])
        for p in errors:
            lines.append(f"• {p.get('label')}: {p.get('reason', 'Pool unavailable / error')}")
    return "\n".join(lines)


def calculate_lp_rewards(reward_pool_egld: float, snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(snapshot, str):
        return calculate_monthly_lp_rewards(reward_pool_egld, snapshot)
    data = snapshot or build_global_snapshot()
    if data.get("complete") is False:
        return {**data, "rows": [], "reward_pool_egld": reward_pool_egld, "reason": "Some active LP pools are unavailable; reward shares cannot be verified"}
    rows = []
    total = safe_float(data.get("total_eligible_egld"))
    for row in data.get("rows", []):
        share = safe_float(row.get("total_egld")) / total if total > 0 else 0.0
        rows.append({**row, "share_pct": share * 100, "reward_egld": share * max(0.0, reward_pool_egld)})
    return {**data, "rows": rows, "reward_pool_egld": reward_pool_egld}


def format_rewards_report(reward_pool_egld: float) -> str:
    data = calculate_lp_rewards(reward_pool_egld)
    if data.get("complete") is False:
        return "⚠️ *WOODY Global LP Rewards*\n\nSome active pools are unavailable. Reward shares are withheld until the full snapshot can be verified."
    if safe_float(data.get("total_eligible_egld")) <= 0:
        return "🎁 *WOODY Global LP Rewards*\n\nNo eligible global LP liquidity found right now."
    reward_pool_saved = save_last_lp_reward_pool(reward_pool_egld)
    lines = [
        "🎁 *WOODY Global LP Rewards*",
        f"Reward pool: *{reward_pool_egld:,.6f} EGLD*",
        f"Total eligible liquidity: *{safe_float(data.get('total_eligible_egld')):,.6f} EGLD*",
        "",
    ]
    for idx, row in enumerate(data.get("rows", []), start=1):
        lines.append(f"{idx}. `{row.get('wallet')}`\n   LP value: *{safe_float(row.get('total_egld')):,.6f} EGLD*\n   Share: *{safe_float(row.get('share_pct')):.4f}%*\n   Reward: *{safe_float(row.get('reward_egld')):,.8f} EGLD*")
    if not reward_pool_saved:
        lines.append("\n⚠️ Reward pool could not be saved; the monthly leaderboard may show an older reward amount.")
    return "\n".join(lines)


def format_pools_report() -> str:
    data = build_global_snapshot()
    lines = ["📦 *WOODY LP Pools Monitored*", ""]
    for idx, pool in enumerate(data.get("pools", []), start=1):
        if pool.get("status_text") in {"excluded", "unverified"}:
            status = str(pool.get("status_text"))
        elif pool.get("ok"):
            status = "active / LP token found"
        else:
            status = "active / " + str(pool.get("status_text") or "LP token missing")
        lines.append(f"{idx}. *{pool.get('label')}*\n   Status: *{status}*\n   Pair: `{pool.get('pair_address') or 'N/A'}`\n   LP token: `{pool.get('lp_token') or 'missing'}`")
        if pool.get("reason"):
            lines.append(f"   Note: _{pool.get('reason')}_")
    return "\n".join(lines)

def current_month_key(now: Optional[datetime] = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return dt.strftime("%Y-%m")


def is_lp_snapshot_day(dt: Optional[datetime] = None) -> bool:
    current = dt or datetime.now(timezone.utc)
    last_day = calendar.monthrange(current.year, current.month)[1]
    return current.day in {1, 15, last_day}


def load_lp_snapshots() -> Dict[str, Any]:
    data = read_json_file(LP_SNAPSHOT_FILE, {"snapshots": []})
    if not isinstance(data, dict):
        return {"snapshots": []}
    snapshots = data.get("snapshots")
    if not isinstance(snapshots, list):
        data["snapshots"] = []
    return data


def save_lp_snapshot(force: bool = False, snapshot_time: Optional[datetime] = None) -> Dict[str, Any]:
    dt = snapshot_time or datetime.now(timezone.utc)
    date_key = dt.strftime("%Y-%m-%d")
    if not force and not is_lp_snapshot_day(dt):
        return {"ok": False, "reason": "not a configured LP snapshot day", "date": date_key}

    store = load_lp_snapshots()
    if not force and any(str(s.get("date")) == date_key for s in store.get("snapshots", [])):
        return {"ok": True, "skipped": True, "reason": "snapshot already exists", "date": date_key}

    live = fetch_lp_holders()
    if not live.get("ok"):
        return live

    total_lp_supply = safe_float(live.get("total_supply"))
    entry = {
        "date": date_key,
        "created_at": dt.isoformat(),
        "pool_address": XEXCHANGE_POOL_ADDRESS,
        "lp_token_id": live.get("lp_token_id"),
        "pool_value_egld": safe_float(live.get("pool_value_egld")),
        "total_lp_supply": total_lp_supply,
        "total_lp_supply_raw": str(live.get("total_supply_raw") or "0"),
        "lp_decimals": safe_int(live.get("lp_decimals", 18), 18),
        "holders": [
            {
                "wallet": h.get("wallet"),
                "lp_amount": safe_float(h.get("lp_amount")),
                "estimated_egld": safe_float(h.get("estimated_egld")),
                "percent_of_total_lp": (safe_float(h.get("lp_amount")) / total_lp_supply * 100) if total_lp_supply > 0 else 0.0,
            }
            for h in live.get("holders", [])
        ],
    }
    store["snapshots"].append(entry)
    store["snapshots"] = sorted(store["snapshots"], key=lambda x: str(x.get("created_at") or x.get("date", "")))[-120:]
    if not write_json_file(LP_SNAPSHOT_FILE, store):
        return {"ok": False, "reason": "LP snapshot could not be saved to persistent storage"}
    logger.info("LP SNAPSHOT SAVED | date=%s holders=%s", date_key, len(entry["holders"]))
    return {"ok": True, "snapshot": entry}


def get_month_lp_snapshots(month_key: Optional[str] = None) -> List[Dict[str, Any]]:
    key = month_key or current_month_key()
    store = load_lp_snapshots()
    snapshots = [s for s in store.get("snapshots", []) if str(s.get("date", "")).startswith(key)]
    return sorted(snapshots, key=lambda x: str(x.get("date", "")))


def _snapshot_total_lp(snap: Dict[str, Any]) -> float:
    holders = snap.get("holders", []) if isinstance(snap.get("holders"), list) else []
    holder_total = sum(safe_float(h.get("lp_amount")) for h in holders)
    # Rewards are distributed only to real-wallet LP holders present in the
    # snapshots.  If an older snapshot does not have a holder list, fall back to
    # the stored total supply so the denominator remains available.
    return holder_total if holder_total > 0 else safe_float(snap.get("total_lp_supply"))


def _snapshot_holder_estimated_egld(holder: Dict[str, Any], snap: Dict[str, Any]) -> float:
    lp_amount = safe_float(holder.get("lp_amount"))
    pool_value_egld = safe_float(snap.get("pool_value_egld"))
    total_lp = safe_float(snap.get("total_lp_supply")) or _snapshot_total_lp(snap)
    if lp_amount > 0 and pool_value_egld > 0 and total_lp > 0:
        return lp_amount / total_lp * pool_value_egld
    return safe_float(holder.get("estimated_egld"))


def is_valid_global_usd_snapshot(snap: Dict[str, Any]) -> bool:
    """Reject corrupt, duplicated or internally inconsistent reward inputs."""
    from math import isfinite
    if snap.get("valuation_complete") is not True:
        return False
    estimate_model = snap.get("reward_valuation_model") == "woody_reserve_ratio_estimate_v1"
    if snap.get("indicative_only") is True and not estimate_model:
        return False
    holders = snap.get("holders")
    pools = snap.get("pools")
    if not isinstance(holders, list) or not holders or not isinstance(pools, list) or not pools:
        return False
    if any(not isinstance(p, dict) or p.get("status") not in {"verified", "excluded"}
           or (p.get("quote_price_confidence") == "indicative" and not estimate_model)
           for p in pools):
        return False
    verified_labels = [p.get("label") for p in pools if p.get("status") == "verified"]
    if (len(verified_labels) != len(REWARD_LP_POOLS)
            or reward_pool_coverage(pools) != REWARD_LP_POOLS.keys()):
        return False
    seen = set()
    total = 0.0
    for holder in holders:
        if not isinstance(holder, dict):
            return False
        wallet = str(holder.get("wallet") or "")
        try:
            value = float(holder.get("estimated_usd"))
        except (TypeError, ValueError, OverflowError):
            return False
        if not wallet or wallet in seen or not isfinite(value) or value <= 0:
            return False
        seen.add(wallet)
        total += value
    try:
        reported = float(snap.get("total_eligible_usd"))
    except (TypeError, ValueError, OverflowError):
        return False
    return (isfinite(reported) and reported > 0 and
            abs(total - reported) <= max(0.01, reported * 0.000001))


def get_month_lp_usd_snapshots(month_key: Optional[str] = None) -> List[Dict[str, Any]]:
    key = month_key or current_month_key()
    store = read_json_file("data/lp_usd_snapshots.json", {"snapshots": []})
    if not isinstance(store, dict) or not isinstance(store.get("snapshots"), list):
        return []
    return sorted([snap for snap in store["snapshots"]
                   if isinstance(snap, dict) and str(snap.get("date", "")).startswith(key)],
                  key=lambda snap: str(snap.get("date", "")))


def required_month_lp_snapshot_dates(month_key: str) -> List[str]:
    """Return scheduled monthly checkpoints on or after the campaign start date."""
    try:
        year, month = (int(x) for x in month_key.split("-"))
        if not 1 <= month <= 12:
            return []
        start_raw = os.getenv("LP_REWARD_CAMPAIGN_START_DATE", "2026-11-15").strip()
        campaign_start = datetime.strptime(start_raw, "%Y-%m-%d").date()
        last_day = calendar.monthrange(year, month)[1]
        checkpoints = sorted({1, 15, last_day})
        return [
            f"{year:04d}-{month:02d}-{day:02d}"
            for day in checkpoints
            if datetime(year, month, day).date() >= campaign_start
        ]
    except (ValueError, TypeError):
        logger.error("Invalid LP_REWARD_CAMPAIGN_START_DATE; expected YYYY-MM-DD")
        return []


def calculate_monthly_lp_snapshot_values(month_key: Optional[str] = None) -> Dict[str, Any]:
    """Use the final monthly checkpoint for rewards; earlier snapshots are records only."""
    snapshots = get_month_lp_usd_snapshots(month_key)
    eligible = [s for s in snapshots if s.get("snapshot_kind") not in {"daily_tracking", "christmas_final_tracking"}
                and is_valid_global_usd_snapshot(s)]
    required = required_month_lp_snapshot_dates(month_key or current_month_key())
    found_dates = [str(s.get("date") or "") for s in eligible]
    # Every checkpoint from the campaign start must exist exactly once. Only
    # the final checkpoint's wallet values determine the reward shares.
    checkpoints_complete = (
        bool(required)
        and len(snapshots) == len(required)
        and all(found_dates.count(date) == 1 for date in required)
    )
    final_date = required[-1] if required else ""
    final_snapshot = next((s for s in eligible if str(s.get("date") or "") == final_date), None)

    rows: List[Dict[str, Any]] = []
    for holder in (final_snapshot or {}).get("holders", []):
        wallet = str(holder.get("wallet") or "")
        value = safe_float(holder.get("estimated_usd"))
        if wallet and value > 0:
            rows.append({"wallet": wallet, "month_end_usd": value})
    rows.sort(key=lambda row: safe_float(row.get("month_end_usd")), reverse=True)
    total_month_end_usd = sum(safe_float(row.get("month_end_usd")) for row in rows)
    for row in rows:
        row["share_pct"] = (
            safe_float(row.get("month_end_usd")) / total_month_end_usd * 100
            if total_month_end_usd > 0 else 0.0
        )
    return {
        "snapshots": eligible,
        "rows": rows,
        "total_month_end_usd": total_month_end_usd,
        "reward_snapshot_date": final_date if final_snapshot else None,
        "excluded_snapshots": len(snapshots) - len(eligible),
        "duplicate_dates": sorted({d for d in found_dates if found_dates.count(d) > 1}),
        "valuation_complete": checkpoints_complete and len(eligible) == len(snapshots)
        and final_snapshot is not None,
        "required_dates": required,
        "missing_dates": [date for date in required if date not in found_dates],
    }


def calculate_monthly_lp_averages(month_key: Optional[str] = None) -> Dict[str, Any]:
    """Backward-compatible alias; monthly reward values now come from the final snapshot."""
    return calculate_monthly_lp_snapshot_values(month_key)


def calculate_monthly_lp_rewards(reward_pool_egld: float, month_key: Optional[str] = None) -> Dict[str, Any]:
    snapshot_values = calculate_monthly_lp_snapshot_values(month_key)
    total = safe_float(snapshot_values.get("total_month_end_usd"))
    if not snapshot_values.get("valuation_complete") or total <= 0:
        return {**snapshot_values, "rows": [], "reward_pool_egld": reward_pool_egld,
                "reason": "Month-end USD snapshot missing or incomplete; rewards withheld"}
    rows: List[Dict[str, Any]] = []
    for row in snapshot_values.get("rows", []):
        share = safe_float(row.get("month_end_usd")) / total
        rows.append({**row, "reward_egld": share * max(0.0, reward_pool_egld)})
    return {**snapshot_values, "rows": rows, "reward_pool_egld": reward_pool_egld}


def save_last_lp_reward_pool(reward_pool_egld: float, month_key: Optional[str] = None) -> bool:
    payload = read_json_file(LP_REWARDS_FILE, {})
    if not isinstance(payload, dict):
        payload = {}
    payload[current_month_key() if month_key is None else month_key] = {"reward_pool_egld": reward_pool_egld, "updated_at": datetime.now(timezone.utc).isoformat()}
    return write_json_file(LP_REWARDS_FILE, payload)


def get_last_lp_reward_pool(month_key: Optional[str] = None) -> float:
    key = month_key or current_month_key()
    payload = read_json_file(LP_REWARDS_FILE, {})
    if isinstance(payload, dict) and isinstance(payload.get(key), dict):
        return safe_float(payload[key].get("reward_pool_egld"))
    return LP_EXPORT_REWARD_POOL_EGLD


def get_lp_holders_text(limit: Optional[int] = None) -> str:
    live = build_live_lp_ownership()
    pools = live.get("pools", [])
    readable = sum(p.get("status") == "readable" for p in pools)
    lines = ["💧 *WOODY LP Holders*", f"Active pools read: *{readable}/{len(REWARD_LP_POOLS)}*", ""]
    for pool in pools:
        summary = (f"{pool.get('holder_count', 0)} wallets" if pool.get("status") == "readable"
                   else "unavailable")
        lines.append(f"• {pool.get('label')}: {summary}")
    lines.extend(["", "_Direct eligible wallet balances by LP token. No reward allocation._"])
    for row in live.get("holders", [])[:limit or 20]:
        positions = [f"{p.get('pool')}: {fmt_lp(p.get('lp_amount'))}" for p in row.get("pools", [])]
        lines.append(f"`{short_wallet(str(row.get('wallet')))}` — " + "; ".join(positions))
    return "\n".join(lines)


def build_live_lp_ownership() -> Dict[str, Any]:
    """Read wallet LP balances without requiring any price or reserve feed."""
    wallets: Dict[str, Dict[str, Any]] = {}
    pools: List[Dict[str, Any]] = []
    for pool in LP_POOLS:
        label = _pool_label(pool)
        status = str(pool.get("status") or "")
        if status == "excluded":
            continue
        if status != "active":
            pools.append({"label": label, "status": "unverified",
                          "reason": str(pool.get("reason") or "Pool not active")})
            continue
        result = get_lp_holders(pool, require_tvl=False)
        if not result.get("ok"):
            pools.append({"label": label, "status": "unverified",
                          "reason": str(result.get("reason") or "LP holders unavailable")})
            continue
        holders = result.get("holders", [])
        pools.append({"label": label, "status": "readable",
                      "lp_token_id": result.get("lp_token_id"),
                      "holder_count": len(holders)})
        for holder in holders:
            wallet = str(holder.get("wallet") or "")
            if not wallet:
                continue
            row = wallets.setdefault(wallet, {"wallet": wallet, "pools": []})
            row["pools"].append({
                "pool": label,
                "lp_token_id": result.get("lp_token_id"),
                "lp_amount": holder.get("lp_amount"),
                "balance_raw": holder.get("balance_raw"),
            })
    return {"holders": sorted(wallets.values(),
                              key=lambda x: (-len(x["pools"]), x["wallet"])),
            "pools": pools}


def get_monthly_lp_leaderboard_text(month_key: Optional[str] = None) -> str:
    """Show the saved month-end USD leaderboard when that campaign is complete."""
    key = month_key or current_month_key()
    data = calculate_monthly_lp_snapshot_values(key)
    if not data.get("valuation_complete"):
        missing = data.get("missing_dates", [])
        missing_text = ", ".join(missing) if missing else "valid monthly checkpoints"
        return (
            f"🏆 *WOODY LP Leaderboard — {key}*\n\n"
            f"Monthly standings are not final yet. Missing or invalid snapshot: *{missing_text}*.\n"
            "Use /lp_leaderboard to see live estimated standings."
        )
    lines = [
        f"🏆 *WOODY LP Leaderboard — {key}*",
        f"_Final snapshot: {data.get('reward_snapshot_date')} · estimated USD value._",
        f"Total eligible liquidity: *{fmt_usd(data.get('total_month_end_usd'))}*",
        "",
    ]
    for rank, row in enumerate(data.get("rows", [])[:50], start=1):
        lines.append(
            f"{rank}. `{short_wallet(str(row.get('wallet')))}` — "
            f"*{fmt_usd(row.get('month_end_usd'))}* · {fmt_pct(row.get('share_pct'))}"
        )
    if not data.get("rows"):
        lines.append("No eligible LP wallets in the final snapshot.")
    lines.extend(["", "_Values are estimates from the saved pool reserves. No rewards are sent automatically._"])
    return "\n".join(lines)


def get_lp_leaderboard_display_text(month_key: Optional[str] = None) -> str:
    """Show finalized snapshot standings when available; otherwise show live estimates."""
    data = calculate_monthly_lp_snapshot_values(month_key or current_month_key())
    if data.get("valuation_complete") or month_key:
        return get_monthly_lp_leaderboard_text(month_key)
    return get_lp_leaderboard_text()


def get_lp_leaderboard_text() -> str:
    """Compact live LP leaderboard with explicit valuation coverage."""
    ownership = build_live_lp_ownership()
    valuation = build_global_usd_valuation()
    valued = {str(row.get("wallet")): row for row in valuation.get("holders", [])}
    pools = ownership.get("pools", [])
    all_ownership_readable = all(p.get("status") == "readable" for p in pools)
    rows = ownership.get("holders", [])
    complete_rows: List[Dict[str, Any]] = []
    partial_rows: List[Dict[str, Any]] = []
    unavailable_rows: List[Dict[str, Any]] = []

    for row in rows:
        wallet = str(row.get("wallet") or "")
        priced = valued.get(wallet)
        if not priced:
            unavailable_rows.append(row)
            continue
        valued_pool_names = {
            str(item.get("pool") or "")
            for item in priced.get("pools", [])
        }
        wallet_pool_names = {
            str(item.get("pool") or "")
            for item in row.get("pools", [])
        }
        fully_valued = (all_ownership_readable
                        and wallet_pool_names.issubset(valued_pool_names))
        (complete_rows if fully_valued else partial_rows).append(row)

    complete_rows.sort(key=lambda row: (
        -safe_float(valued.get(str(row.get("wallet")), {}).get("estimated_usd")),
        str(row.get("wallet")),
    ))
    partial_rows.sort(key=lambda row: (
        -safe_float(valued.get(str(row.get("wallet")), {}).get("estimated_usd")),
        str(row.get("wallet")),
    ))
    unavailable_rows.sort(key=lambda row: str(row.get("wallet")))

    priced_pool_count = sum(p.get("status") == "verified"
                            for p in valuation.get("pools", []))
    configured_count = sum(str(p.get("status") or "") == "active"
                           for p in LP_POOLS)
    lines = [
        "🏆 *WOODY LP Leaderboard*",
        "_Live liquidity · estimated USD values · no rewards._",
        f"Pools priced: *{priced_pool_count}/{configured_count}*",
        "",
    ]
    if priced_pool_count != configured_count or not all_ownership_readable:
        lines.append("_Partial coverage: these standings are not eligible for rewards._")
    if not rows:
        lines.append("No wallets with readable LP positions right now.")

    displayed = 0
    for rank, row in enumerate(complete_rows, 1):
        if displayed >= 20:
            break
        wallet = str(row.get("wallet") or "")
        priced = valued[wallet]
        pool_count = len(row.get("pools", []))
        lines.append(
            f"{rank}. `{short_wallet(wallet)}` — "
            f"*~{fmt_usd(priced.get('estimated_usd'))}* · "
            f"{pool_count} pool{'s' if pool_count != 1 else ''}"
        )
        displayed += 1

    if partial_rows and displayed < 20:
        lines.extend(["", "*Partial valuation · ranking may be incomplete:*"])
        for row in partial_rows:
            if displayed >= 20:
                break
            wallet = str(row.get("wallet") or "")
            priced = valued[wallet]
            pool_count = len(row.get("pools", []))
            lines.append(
                f"• `{short_wallet(wallet)}` — "
                f"*≥ ~{fmt_usd(priced.get('estimated_usd'))}* · "
                f"{pool_count} pool{'s' if pool_count != 1 else ''}"
            )
            displayed += 1

    if unavailable_rows and displayed < 20:
        lines.extend(["", "*USD value unavailable:*"])
        for row in unavailable_rows:
            if displayed >= 20:
                break
            wallet = str(row.get("wallet") or "")
            pool_count = len(row.get("pools", []))
            lines.append(
                f"• `{short_wallet(wallet)}` — USD value unavailable · "
                f"{pool_count} pool{'s' if pool_count != 1 else ''}"
            )
            displayed += 1

    pending = [p for p in pools if p.get("status") != "readable"]
    if pending:
        labels = ", ".join(str(p.get("label") or "unknown pool")
                           for p in pending)
        lines.extend(["", f"Ownership data unavailable for: {labels}."])
    lines.extend(["", "_~ estimate; ≥ indicates a partial value._"])
    return "\n".join(lines)


def format_lp_snapshot_confirmation(snapshot: Dict[str, Any]) -> str:
    created_at = str(snapshot.get("created_at") or "")
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00")) if created_at else datetime.now(timezone.utc)
    except ValueError:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    holders = snapshot.get("holders", []) if isinstance(snapshot.get("holders"), list) else []
    return (
        "📸 LP Snapshot saved successfully\n\n"
        "Pool: WOODY/EGLD xExchange\n"
        f"LP holders: {len(holders)}\n"
        f"Total LP value: {safe_float(snapshot.get('pool_value_egld')):,.6f} EGLD\n"
        f"Date: {dt.strftime('%d.%m.%Y %H:%M')}"
    )


def get_lp_snapshots_text() -> str:
    snapshots = get_month_lp_usd_snapshots()
    month_key = current_month_key()
    required = required_month_lp_snapshot_dates(month_key)
    checkpoint_days = ", ".join(str(int(date[-2:])) for date in required) or "none"
    campaign_start = os.getenv("LP_REWARD_CAMPAIGN_START_DATE", "2026-11-15").strip()
    lines = ["📸 *WOODY Global LP USD Snapshots*",
             f"Month: *{month_key}*",
             f"Reward checkpoints: days *{checkpoint_days}*",
             f"Campaign start: *{campaign_start}*",
             "Month-end value recorded after *23:00 Europe/Berlin*.",
             "Use /lp_snapshots daily for daily tracking.", ""]
    if not snapshots:
        return "\n".join(lines + ["No eligible global USD snapshots saved yet."])
    for snap in snapshots:
        coverage = len(reward_pool_coverage(snap.get("pools")))
        valid = is_valid_global_usd_snapshot(snap)
        summary = (f"{fmt_usd(snap.get('total_eligible_usd'))} ({len(snap.get('holders', []))} wallets)"
                   if valid else "incomplete / not eligible for rewards")
        lines.append(f"• {snap.get('date')}: {coverage}/{len(REWARD_LP_POOLS)} pools · {summary}")
    return "\n".join(lines)


def get_lp_rewards_help_text() -> str:
    saved_pool = get_last_lp_reward_pool()
    lines = [
        "🎁 *LP Rewards*",
        "Rewards use only the final monthly snapshot; snapshots from days 1 and 15 are retained for tracking.",
        "",
        "Formula:",
        "`Reward = Wallet month-end USD value / Total month-end USD value * Monthly EGLD reward pool`",
        "",
        "Use command:",
        "`/lp_rewards X`",
        "",
        "Example:",
        "`/lp_rewards 5`",
        "",
        "_Pool values use WOODY reserve ratios; indexer-sourced pools are estimates. The bot prepares a manual payout report and never sends EGLD automatically._",
    ]
    if saved_pool > 0:
        lines.extend(["", f"Last saved reward pool for export: *{saved_pool:,.6f} EGLD*"])
    return "\n".join(lines)


def get_lp_rewards_text(reward_pool_egld: float, month_key: Optional[str] = None) -> str:
    data = calculate_monthly_lp_rewards(reward_pool_egld, month_key)
    if not data.get("valuation_complete") or not data.get("rows"):
        return "⚠️ *LP Rewards*\n\nEligible monthly LP snapshots are missing or incomplete. No reward allocations available."
    lines = ["🎁 *WOODY LP Rewards — Monthly estimated USD-weighted*",
             f"Reward pool: *{reward_pool_egld:,.6f} EGLD*",
             f"Reward basis: final snapshot *{data.get('reward_snapshot_date') or 'missing'}* (USD/USDT equivalent)",
             "_Pool reserve-ratio values are estimates; a snapshot may include indicative indexer data._", ""]
    for row in data["rows"]:
        lines.append(f"`{short_wallet(str(row.get('wallet')))}` "
                     f"{fmt_usd(row.get('month_end_usd'))} | "
                     f"{fmt_pct(row.get('share_pct'))} | "
                     f"{fmt_egld(row.get('reward_egld'))}")
    return "\n".join(lines)


def build_lp_export_csv(reward_pool_egld: Optional[float] = None,
                        month_key: Optional[str] = None) -> Tuple[bytes, str]:
    key = month_key or current_month_key()
    pool = get_last_lp_reward_pool(key) if reward_pool_egld is None else safe_float(reward_pool_egld)
    if not math.isfinite(pool) or pool <= 0:
        raise ValueError("Provide a positive EGLD budget: /lp_export YYYY-MM EGLD")
    data = calculate_monthly_lp_rewards(pool, key)
    if not data.get("valuation_complete") or not data.get("rows"):
        raise ValueError("Eligible monthly LP snapshots are missing or incomplete; reward export withheld")
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["wallet_address", "month_end_value_usd", "percent_of_total", "reward_egld"])
    for row in data["rows"]:
        writer.writerow([row.get("wallet"),
                         f"{safe_float(row.get('month_end_usd')):.8f}",
                         f"{safe_float(row.get('share_pct')):.8f}",
                         f"{safe_float(row.get('reward_egld')):.18f}"])
    return output.getvalue().encode("utf-8"), f"woody_lp_rewards_{key}.csv"


def get_pools_text(title: str = "📦 *WOODY Pools*") -> str:
    blocks: List[str] = []
    total_usd = 0.0

    active_pools = [
        pool for pool in LP_POOLS
        if str(pool.get("status") or "") == "active"
    ]
    for idx, pool in enumerate(active_pools, start=1):
        label = _pool_label(pool)
        snap = get_configured_pool_snapshot(pool)
        if not snap.get("ok"):
            blocks.append(f"{idx}. *{label}*\nWOODY pool read error: {snap.get('reason')}")
            continue

        pool_value = safe_float(snap.get("pool_value_usd"))
        total_usd += pool_value
        value_line = f"${pool_value:,.2f}" if pool_value > 0 else f"unavailable ({snap.get('value_reason')})"
        blocks.append(
            f"{idx}. *{label}*\n"
            f"WOODY: {safe_float(snap.get('woody_amount')):,.2f}\n"
            f"{snap.get('pair_symbol', '?')}: {safe_float(snap.get('pair_amount')):,.6f}\n"
            f"Value: {value_line}"
        )

    return (
        f"{title}\n\n"
        + "\n\n".join(blocks)
        + f"\n\n*Total liquidity across all WOODY pools:* `${total_usd:,.2f}`"
    )


def _format_ts(ts: int) -> str:
    if ts <= 0:
        return "N/A"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ts))


def _parse_chat_id(raw: str) -> Tuple[bool, bool]:
    text = str(raw or "").strip()
    if not text:
        return False, False
    if text in {"123456789", "-1001234567890"}:
        return False, True
    try:
        int(text)
        return True, False
    except Exception:
        return False, True


def get_diagnostic_warnings(no_woody_minutes: int = 30) -> List[str]:
    warnings: List[str] = []
    private_ok, private_placeholder = _parse_chat_id(PRIVATE_CHAT_ID)
    group_ok, group_placeholder = _parse_chat_id(GROUP_CHAT_ID)

    if not private_ok:
        warnings.append("TELEGRAM_PRIVATE_CHAT_ID missing or invalid")
    if not group_ok:
        warnings.append("TELEGRAM_GROUP_CHAT_ID missing or invalid")
    if private_placeholder:
        warnings.append("TELEGRAM_PRIVATE_CHAT_ID appears to be a placeholder")
    if group_placeholder:
        warnings.append("TELEGRAM_GROUP_CHAT_ID appears to be a placeholder")
    if ENABLE_PRIVATE_ALERTS and private_ok and (not ENABLE_GROUP_ALERTS or not group_ok):
        warnings.append("Alerts are currently routed only to private chat")
    if not WS_CONNECTED:
        warnings.append("WebSocket is not connected")

    now = int(time.time())
    if LAST_WOODY_TX_AT <= 0 or (now - LAST_WOODY_TX_AT) > (no_woody_minutes * 60):
        warnings.append("Low recent WOODY activity detected")

    for warning in warnings:
        logger.warning("DIAGNOSTIC_WARNING | %s", warning)
    return warnings


def get_ai_status_text(is_public: bool = False) -> str:
    best = get_best_price()
    last_buy = LAST_ALERTS.get("BUY", {})
    last_sell = LAST_ALERTS.get("SELL", {})
    warnings = get_diagnostic_warnings()

    lines = [
        "🧠 *AI Core Status*",
        "",
        f"Core engine: *{'🟢 ONLINE' if WS_TASK and not WS_TASK.done() else '🔴 OFFLINE'}*",
        f"WebSocket health: *{'Healthy' if WS_CONNECTED else 'Degraded'}*",
        f"Subscribed pool contracts: *{len(WATCHED_POOLS)}*",
        f"Pending roots queue: *{len(ROOT_PENDING)}*",
        f"Last processed root: *{_format_ts(LAST_ROOT_PROCESSED_AT)}*",
        f"Last alert time: *{_format_ts(LAST_ALERT_SENT_AT)}*",
        f"Last market activity: *{_format_ts(LAST_WOODY_TX_AT)}*",
        f"Last BUY / SELL: *{_format_ts(safe_int(last_buy.get('time'), 0))}* / *{_format_ts(safe_int(last_sell.get('time'), 0))}*",
        f"Holders count: *{LAST_HOLDERS_COUNT if LAST_HOLDERS_COUNT is not None else 'N/A'}*",
        f"WOODY price estimate: *${safe_float(best.get('price_usd')):.10f}*" if best else "WOODY price estimate: *N/A*",
        f"AI health score: *{max(1, 100 - len(warnings) * 12)}/100*",
        f"Monitoring quality: *{'High' if len(warnings) <= 1 else 'Moderate' if len(warnings) <= 3 else 'Needs attention'}*",
        f"EGLD/USD source: *{LAST_EGLD_USD_SOURCE}*",
    ]

    if warnings:
        lines.append("")
        lines.append("⚠️ *Diagnostics warnings:*")
        lines.extend([f"• {w}" for w in warnings])
    else:
        lines.append("")
        lines.append("✅ No active diagnostic warnings.")

    if is_public:
        lines.append("")
        lines.append("🔒 Public-safe summary (no secrets exposed).")

    return "\n".join(lines)


def get_bot_status_text() -> str:
    return (
        "🤖 *Bot Status*\n\n"
        f"WebSocket: *{'RUNNING' if WS_CONNECTED else 'DISCONNECTED'}*\n"
        f"Roots in queue: *{len(ROOT_PENDING)}*\n"
        f"Roots processed: *{len(ROOT_PROCESSED)}*\n"
        f"Last holders count: *{LAST_HOLDERS_COUNT if LAST_HOLDERS_COUNT is not None else 'N/A'}*\n"
        f"Thresholds: *min ${MIN_ALERT_USD} / big ${BIG_ALERT_USD} / whale ${WHALE_ALERT_USD} / super ${SUPER_WHALE_ALERT_USD}*\n"
        f"Private alerts: *{'ON' if (ENABLE_PRIVATE_ALERTS and PRIVATE_CHAT_ID) else 'OFF'}*\n"
        f"Group alerts: *{'ON' if (ENABLE_GROUP_ALERTS and GROUP_CHAT_ID) else 'OFF'}*"
    )


def get_diagnostics_text() -> str:
    last_alert = (
        time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(LAST_ALERT_SENT_AT))
        if LAST_ALERT_SENT_AT > 0
        else "N/A"
    )
    return (
        "🧪 *Diagnostics*\n\n"
        f"API OK: *{API_OK_COUNT}*\n"
        f"API FAIL: *{API_FAIL_COUNT}*\n"
        f"Last API error: `{LAST_API_ERROR}`\n"
        f"Last processed tx: `{LAST_TX_PROCESSED or 'N/A'}`\n"
        f"Last alert sent: *{last_alert}*\n"
        f"Pending roots: *{len(ROOT_PENDING)}*"
    )

# =========================================================
# TELEGRAM UI
# =========================================================
def is_admin_user(user_id: Optional[int]) -> bool:
    return bool(user_id is not None and ADMIN_TELEGRAM_ID and str(user_id) == ADMIN_TELEGRAM_ID)


def is_public_menu_context(chat_type: Optional[str], user_id: Optional[int]) -> bool:
    if chat_type in {"group", "supergroup"}:
        return True
    if chat_type == "private":
        return not is_admin_user(user_id)
    return True


def _menu_keyboard(rows: List[List[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def public_menu_keyboard() -> InlineKeyboardMarkup:
    return _menu_keyboard([
        [InlineKeyboardButton("📊 Market", callback_data="menu_market")],
        [InlineKeyboardButton("💧 LP & Rewards", callback_data="menu_lp")],
        [InlineKeyboardButton("🧠 AI & Insights", callback_data="menu_ai")],
        [InlineKeyboardButton("📈 Chart", url=CHART_URL)],
        [InlineKeyboardButton("🟢 Buy WOODY", url=BUY_XEXCHANGE_URL)],
        [InlineKeyboardButton("𝕏 Twitter", url=TWITTER_URL)],
    ])


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return _menu_keyboard([
        [InlineKeyboardButton("📊 Market", callback_data="menu_market")],
        [InlineKeyboardButton("💧 LP & Rewards", callback_data="menu_lp")],
        [InlineKeyboardButton("🧠 AI & Insights", callback_data="menu_ai")],
        [InlineKeyboardButton("🔐 Admin Tools", callback_data="menu_admin")],
        [InlineKeyboardButton("📈 Chart", url=CHART_URL)],
        [InlineKeyboardButton("🟢 xExchange", url=BUY_XEXCHANGE_URL), InlineKeyboardButton("🟢 OneDex", url=BUY_ONEDEX_URL)],
        [InlineKeyboardButton("🟢 JEX", url=BUY_JEX_URL)],
        [InlineKeyboardButton("𝕏 Twitter", url=TWITTER_URL)],
    ])


def market_menu_keyboard(is_public: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("💰 Price", callback_data="price"), InlineKeyboardButton("💧 Liquidity", callback_data="liquidity")],
        [InlineKeyboardButton("👥 Holders", callback_data="holders"), InlineKeyboardButton("📦 Pools", callback_data="pools")],
        [InlineKeyboardButton("📊 Volume 24h", callback_data="volume_24h")],
        [InlineKeyboardButton("📈 Chart", url=CHART_URL), InlineKeyboardButton("🟢 Buy", url=BUY_XEXCHANGE_URL)],
        [InlineKeyboardButton("◀️ Back", callback_data="menu_back")],
    ]
    if not is_public:
        rows.insert(2, [InlineKeyboardButton("🏆 Top Holders", callback_data="top_holders"), InlineKeyboardButton("🔥 Top Volume", callback_data="top_volume")])
        rows.insert(3, [InlineKeyboardButton("🟢 Last Buy", callback_data="last_buy"), InlineKeyboardButton("🔴 Last Sell", callback_data="last_sell")])
    return _menu_keyboard(rows)


def lp_menu_keyboard() -> InlineKeyboardMarkup:
    return _menu_keyboard([
        [InlineKeyboardButton("🪙 LP Holders", callback_data="lp_holders"), InlineKeyboardButton("🏆 Leaderboard", callback_data="lp_leaderboard")],
        [InlineKeyboardButton("📸 Snapshots", callback_data="lp_snapshots"), InlineKeyboardButton("🎁 Rewards", callback_data="lp_rewards")],
        [InlineKeyboardButton("📄 Export CSV", callback_data="lp_export")],
        [InlineKeyboardButton("◀️ Back", callback_data="menu_back")],
    ])


def ai_menu_keyboard() -> InlineKeyboardMarkup:
    return _menu_keyboard([
        [InlineKeyboardButton("🧠 AI Core", callback_data="ai_status"), InlineKeyboardButton("🧭 AI Signal", callback_data="ai_recommendation")],
        [InlineKeyboardButton("📈 Summary", callback_data="market_summary"), InlineKeyboardButton("🧠 Analysis", callback_data="ai_analysis")],
        [InlineKeyboardButton("🌍 Context", callback_data="market_context")],
        [InlineKeyboardButton("⚠️ Risk Radar", callback_data="risk_radar"), InlineKeyboardButton("🧠 Market Pulse", callback_data="market_pulse")],
        [InlineKeyboardButton("◀️ Back", callback_data="menu_back")],
    ])


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    return _menu_keyboard([
        [InlineKeyboardButton("🧠 Wallet Intel", callback_data="wallet_intelligence"), InlineKeyboardButton("📈 Accumulation", callback_data="accumulation_detection")],
        [InlineKeyboardButton("⚠️ Fake Pump", callback_data="fake_pump_detection"), InlineKeyboardButton("🧪 Diagnostics", callback_data="diagnostics")],
        [InlineKeyboardButton("🤖 Bot Status", callback_data="bot_status")],
        [InlineKeyboardButton("🔐 Hatom Watch (Private)", callback_data="hatom_watch")],
        [InlineKeyboardButton("◀️ Back", callback_data="menu_back")],
    ])

def start_caption(is_public: bool) -> str:
    if is_public:
        return (
            "🪶 *WOODY Monitor V2*\n\n"
            "Live monitoring for WOODY:\n"
            "• Price\n"
            "• Liquidity\n"
            "• LP Rewards reports\n"
            "• Holders\n"
            "• Chart & Buy\n\n"
            "Choose an option 👇"
        )
    return (
        "🪶 *WOODY Monitor V2 • Admin Menu*\n\n"
        "Live monitoring for WOODY:\n"
        "• BUY/SELL alerts\n"
        "• Price & Liquidity\n"
        "• Holders & Volume analytics\n"
        "• Pool insights & LP Rewards\n"
        "• Bot health\n\n"
        "Choose an option 👇"
    )


async def send_start_menu(
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    chat_type: Optional[str],
    user_id: Optional[int],
) -> None:
    is_public = is_public_menu_context(chat_type, user_id)
    keyboard = public_menu_keyboard() if is_public else main_menu_keyboard()
    logger.info("MENU PUBLIC LOADED" if is_public else "MENU PRIVATE ADMIN LOADED")
    if file_exists(BANNER_IMAGE):
        with open(image_path(BANNER_IMAGE), "rb") as photo:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=InputFile(photo),
                caption=start_caption(is_public),
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=keyboard,
            )
    else:
        await context.bot.send_message(
            chat_id=chat_id,
            text=start_caption(is_public),
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=keyboard,
        )


async def send_alert_to_targets(
    context: ContextTypes.DEFAULT_TYPE,
    image_name: str,
    caption: str,
) -> Tuple[int, int]:
    """Return (attempted, accepted) for Telegram API sends."""
    global LAST_ALERT_SENT_AT
    targets = chat_targets()
    if not targets:
        logger.warning("No alert targets configured")
        return 0, 0

    accepted = 0
    for target in targets:
        try:
            resolved_image = image_name if file_exists(image_name) else (BANNER_IMAGE if file_exists(BANNER_IMAGE) else "")
            if resolved_image:
                with open(image_path(resolved_image), "rb") as photo:
                    await context.bot.send_photo(
                        chat_id=target,
                        photo=InputFile(photo),
                        caption=caption,
                        parse_mode=ParseMode.MARKDOWN,
                    )
            else:
                await context.bot.send_message(
                    chat_id=target,
                    text=caption,
                    parse_mode=ParseMode.MARKDOWN,
                    disable_web_page_preview=True,
                )
            accepted += 1
            logger.info("Alert sent to %s", target)
            LAST_ALERT_SENT_AT = int(time.time())
        except Exception as exc:
            logger.warning("[ALERT ERROR] %s -> %s", target, exc)
    return len(targets), accepted


async def x_official_posts_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Relay new original posts from the official WOODY X account."""
    if not ENABLE_X_OFFICIAL_ALERTS:
        return
    if not X_POSTS_READER.enabled:
        logger.warning("X official alerts enabled but X_BEARER_TOKEN/X_OFFICIAL_USERNAME is missing")
        return
    try:
        posts = await asyncio.to_thread(X_POSTS_READER.new_posts)
        for post in posts:
            post_id = str(post.get("id") or "").strip()
            text = str(post.get("text") or "").strip()
            if not post_id:
                continue
            url = post_url(X_OFFICIAL_USERNAME, post_id)
            caption = "🐦 WOODY Official X\n\n" + text + "\n\n" + url
            media = post_media(post)
            targets = chat_targets()
            for target in targets:
                try:
                    if media and media.get("url"):
                        await context.bot.send_photo(chat_id=target, photo=media["url"], caption=caption)
                    else:
                        await context.bot.send_message(chat_id=target, text=caption, disable_web_page_preview=False)
                    logger.info("Official X post relayed | post_id=%s target=%s", post_id, target)
                except Exception as exc:
                    logger.warning("Official X relay failed | post_id=%s target=%s error=%s", post_id, target, exc)
    except Exception as exc:
        logger.warning("X official posts check failed: %s", exc)


# =========================================================
# TRANSACTION CLASSIFIER
# =========================================================
def operation_token(op: dict) -> str:
    return str(op.get("identifier") or op.get("tokenIdentifier") or "")


def operation_amount(op: dict) -> float:
    return amount_from_raw(op.get("value", "0"), op.get("decimals", 18))


def detect_pool_dex(tx: dict) -> str:
    addresses = set()

    for op in tx.get("operations") or []:
        s = op.get("sender")
        r = op.get("receiver")
        if s:
            addresses.add(s)
        if r:
            addresses.add(r)

    for pool_addr, label in WATCHED_POOLS.items():
        if pool_addr in addresses:
            return label

    # Routed swaps may expose only the wallet-to-router leg when quote-side
    # transfers are missing from the API response.
    router_address = str(ROUTER_ADDRESS or "").strip()
    if router_address and router_address in addresses:
        return "Router"

    for lp_token, label in LP_TOKEN_LABELS.items():
        if tx_contains_token(tx, lp_token):
            return label

    return "Unknown"


def liquidity_pair_from_lp_flows(flows: Dict[str, float]) -> Optional[str]:
    """Only assert a specific pair when its exact LP token reached/left the wallet."""
    candidates = [label for label, token in REWARD_LP_POOLS.items()
                  if safe_float(flows.get(token)) > 0]
    return candidates[0] if len(candidates) == 1 else None


def is_lp_token(token: str) -> bool:
    token_id = str(token or "").strip()
    token_symbol = symbol(token_id).upper()
    return token_id in LP_TOKEN_IDS or "LP" in token_symbol or any(token_id.upper() == lp.upper() for lp in LP_TOKEN_IDS)


def pick_real_wallet_candidates(tx: dict) -> List[str]:
    counts: Dict[str, int] = {}

    for addr in [tx.get("sender", ""), tx.get("receiver", "")]:
        if is_real_wallet(addr):
            counts[addr] = counts.get(addr, 0) + 3

    for op in tx.get("operations") or []:
        for field in ("sender", "receiver"):
            addr = op.get(field, "")
            if is_real_wallet(addr):
                counts[addr] = counts.get(addr, 0) + 1

    return [addr for addr, _ in sorted(counts.items(), key=lambda x: x[1], reverse=True)]


def choose_real_wallet(tx: dict) -> Optional[str]:
    counts: Dict[str, int] = {}

    for addr in [tx.get("sender", ""), tx.get("receiver", "")]:
        if is_real_wallet(addr):
            counts[addr] = counts.get(addr, 0) + 3

    for op in tx.get("operations") or []:
        for field in ("sender", "receiver"):
            addr = op.get(field, "")
            if is_real_wallet(addr):
                counts[addr] = counts.get(addr, 0) + 1

    if not counts:
        return None

    return sorted(counts.items(), key=lambda x: x[1], reverse=True)[0][0]


def choose_wallet_by_woody_delta(tx: dict) -> Optional[str]:
    candidates = pick_real_wallet_candidates(tx)
    if not candidates:
        return None

    best_wallet: Optional[str] = None
    best_abs_delta = 0.0
    best_rank = len(candidates) + 1

    for rank, candidate in enumerate(candidates):
        sent, received = get_wallet_flows_aggregated(tx, candidate)
        woody_delta = received.get(WOODY, 0.0) - sent.get(WOODY, 0.0)
        logger.info(
            "TX DEBUG | stage=WALLET_WOODY_DELTA_CANDIDATE wallet=%s woody_delta=%s rank=%s",
            candidate, woody_delta, rank
        )
        if abs(woody_delta) > best_abs_delta or (abs(woody_delta) == best_abs_delta and rank < best_rank):
            best_wallet = candidate
            best_abs_delta = abs(woody_delta)
            best_rank = rank

    if best_wallet and best_abs_delta > 0:
        logger.info(
            "TX DEBUG | stage=WALLET_WOODY_DELTA_SELECTED wallet=%s woody_abs_delta=%s",
            best_wallet, best_abs_delta
        )
        return best_wallet

    fallback = choose_real_wallet(tx)
    logger.info(
        "TX DEBUG | stage=WALLET_WOODY_DELTA_FALLBACK wallet=%s reason=NO_NONZERO_WOODY_DELTA_CANDIDATE",
        fallback
    )
    return fallback


def get_wallet_flows(tx: dict, wallet: str) -> Tuple[Dict[str, float], Dict[str, float]]:
    sent: Dict[str, float] = {}
    received: Dict[str, float] = {}

    def add(token: str, amount: float, from_addr: str, to_addr: str) -> None:
        if not token or amount <= 0:
            return
        if from_addr == wallet:
            sent[token] = sent.get(token, 0.0) + amount
        if to_addr == wallet:
            received[token] = received.get(token, 0.0) + amount

    def as_amount(entry: Dict[str, Any]) -> float:
        if "value" in entry:
            return operation_amount(entry)
        return safe_float(entry.get("amount"))

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return

        token = str(
            node.get("identifier")
            or node.get("tokenIdentifier")
            or node.get("token")
            or node.get("ticker")
            or ""
        )
        sender = str(node.get("sender") or node.get("from") or node.get("owner") or "")
        receiver = str(node.get("receiver") or node.get("to") or node.get("destination") or "")
        amount = as_amount(node)
        if token and amount > 0 and (sender == wallet or receiver == wallet):
            add(token, amount, sender, receiver)

        transfer_like_keys = {
            "operations", "transfers", "results", "events", "logs", "innerResults",
            "innerTransactions", "scResults", "smartContractResults", "tokens", "payment", "payments", "arguments",
        }
        for key, value in node.items():
            if isinstance(value, (dict, list)):
                if key in transfer_like_keys or isinstance(value, list):
                    walk(value)

    top_sender = str(tx.get("sender") or "")
    top_receiver = str(tx.get("receiver") or "")
    top_value = amount_from_raw(tx.get("value", "0"), 18)
    if top_value > 0 and (top_sender == wallet or top_receiver == wallet):
        add("EGLD", top_value, top_sender, top_receiver)

    walk(tx)

    return sent, received


def tx_contains_token(tx: dict, token_id: str) -> bool:
    needle = str(token_id or "").strip().lower()
    if not needle:
        return False

    def has_text(value: Any) -> bool:
        return needle in str(value or "").lower()
    logged_flags = {
        "scr": False,
        "op": False,
        "inner": False,
    }

    def log_context(path: str, key: str, value: Any) -> None:
        path_low = path.lower()
        if ("smartcontractresults" in path_low or "scresults" in path_low or "results" in path_low) and not logged_flags["scr"]:
            logged_flags["scr"] = True
            logger.info("TX DEBUG | stage=WOODY_FOUND_IN_SCR path=%s key=%s value=%s", path, key, value)
        if "operations" in path_low and not logged_flags["op"]:
            logged_flags["op"] = True
            logger.info("TX DEBUG | stage=WOODY_FOUND_IN_OPERATION path=%s key=%s value=%s", path, key, value)
        if ("innerresults" in path_low or "innertransactions" in path_low or "innertransfers" in path_low) and not logged_flags["inner"]:
            logged_flags["inner"] = True
            logger.info("TX DEBUG | stage=WOODY_FOUND_IN_INNER_TRANSFER path=%s key=%s value=%s", path, key, value)

    def walk(node: Any, path: str = "tx") -> bool:
        if isinstance(node, dict):
            for key, value in node.items():
                current_path = f"{path}.{key}"
                if isinstance(value, (dict, list)):
                    if walk(value, current_path):
                        return True
                    continue
                if has_text(value):
                    log_context(path, key, value)
                    return True
            return False
        if isinstance(node, list):
            for idx, item in enumerate(node):
                if walk(item, f"{path}[{idx}]"):
                    return True
            return False
        if has_text(node):
            log_context(path, "value", node)
            return True
        return False

    return walk(tx)




def _hex_to_text(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("0x"):
        raw = raw[2:]
    if len(raw) % 2 == 1:
        raw = "0" + raw
    try:
        return bytes.fromhex(raw).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def _hex_to_int(value: str) -> int:
    raw = str(value or "").strip()
    if raw.startswith("0x"):
        raw = raw[2:]
    try:
        return int(raw, 16)
    except Exception:
        return 0


def extract_scr_transfers(tx: dict) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    containers = []
    for key in ("results", "smartContractResults", "scResults"):
        val = tx.get(key)
        if isinstance(val, list):
            containers.extend(val)

    def add_transfer(token: str, amount_raw: int, sender: str, receiver: str) -> None:
        if not token or amount_raw <= 0:
            return
        decimals = 18
        t_up = symbol(token).upper()
        if "USDC" in token.upper() or t_up == "USDC":
            decimals = 6
        amount = amount_raw / (10 ** decimals)
        out.append({"token": token, "amount": amount, "sender": sender, "receiver": receiver})
        logger.info("TX DEBUG | stage=SCR_TRANSFER_DECODED token=%s amount=%s sender=%s receiver=%s", token, amount, sender, receiver)

    for scr in containers:
        if not isinstance(scr, dict):
            continue
        sender = str(scr.get("sender") or scr.get("from") or "")
        receiver = str(scr.get("receiver") or scr.get("to") or "")
        data = str(scr.get("data") or "")
        parts = data.split("@") if data else []
        if not parts:
            continue
        fn = parts[0]
        if fn in {"ESDTTransfer", "MultiESDTNFTTransfer"}:
            decoded = [_hex_to_text(x) for x in parts[1:]]
            # try direct token/amount pairs from args
            for i, text in enumerate(decoded):
                if "-" in text and len(text) >= 4:
                    token = text
                    amount_raw = _hex_to_int(parts[i + 2]) if i + 2 < len(parts) else 0
                    add_transfer(token, amount_raw, sender, receiver)

    return out


def get_scr_flows(tx: dict, wallet: str) -> Tuple[Dict[str, float], Dict[str, float]]:
    """Extract token flows for *wallet* from Smart Contract Results (SCR) operations.

    xExchange and OneDex routed swaps often return the quote token to the user
    via an SCR's nested ``operations`` list rather than in the main transaction
    operations.  This function iterates every SCR entry and processes its
    ``operations`` sub-array the same way ``get_wallet_flows`` processes the
    top-level operations, so those quote-token transfers are not missed.
    """
    sent: Dict[str, float] = {}
    received: Dict[str, float] = {}

    containers: List[dict] = []
    for key in ("results", "smartContractResults", "scResults"):
        val = tx.get(key)
        if isinstance(val, list):
            containers.extend(val)

    for scr in containers:
        if not isinstance(scr, dict):
            continue

        # Process the SCR's own operations sub-list
        for op in scr.get("operations") or []:
            if not isinstance(op, dict):
                continue
            token = str(
                op.get("identifier")
                or op.get("tokenIdentifier")
                or op.get("token")
                or op.get("ticker")
                or ""
            )
            if not token:
                continue
            op_sender = str(op.get("sender") or op.get("from") or "")
            op_receiver = str(op.get("receiver") or op.get("to") or "")
            amount = operation_amount(op) if "value" in op else safe_float(op.get("amount"))
            if amount <= 0:
                continue
            if op_sender == wallet:
                sent[token] = sent.get(token, 0.0) + amount
                logger.info(
                    "TX DEBUG | stage=SCR_OP_FLOW direction=SENT token=%s amount=%s wallet=%s op_sender=%s op_receiver=%s",
                    token, amount, wallet, op_sender, op_receiver,
                )
            if op_receiver == wallet:
                received[token] = received.get(token, 0.0) + amount
                logger.info(
                    "TX DEBUG | stage=SCR_OP_FLOW direction=RECEIVED token=%s amount=%s wallet=%s op_sender=%s op_receiver=%s",
                    token, amount, wallet, op_sender, op_receiver,
                )

    return sent, received


def get_wallet_flows_aggregated(tx: dict, wallet: str) -> Tuple[Dict[str, float], Dict[str, float]]:
    """Aggregate wallet flows across operations, SCR operations, and decoded SCR transfers."""
    sent, received = get_wallet_flows(tx, wallet)
    scr_sent, scr_received = get_scr_flows(tx, wallet)

    for token, amount in scr_sent.items():
        sent[token] = sent.get(token, 0.0) + amount
    for token, amount in scr_received.items():
        received[token] = received.get(token, 0.0) + amount

    for tr in extract_scr_transfers(tx):
        if tr["sender"] == wallet:
            sent[tr["token"]] = sent.get(tr["token"], 0.0) + tr["amount"]
        if tr["receiver"] == wallet:
            received[tr["token"]] = received.get(tr["token"], 0.0) + tr["amount"]

    logger.info("TX DEBUG | stage=FINAL_WALLET_AGGREGATION wallet=%s sent=%s received=%s", wallet, sent, received)
    return sent, received


def is_quote_token(token: str) -> bool:
    token_id = str(token or "")
    token_up = symbol(token_id).upper()
    configured_quotes = {
        WEGLD.upper(),
        JEX.upper(),
        MEX.upper(),
        BOBER.upper(),
        ONE.upper(),
        USDC_HINT.upper(),
        "ONE",
    }
    return (
        token_id.upper() in configured_quotes
        or token_up in {"WEGLD", "XEGLD", "EGLD", "USDC", "USDT", "MEX", "JEX", "ONE", "BOBER"}
        or USDC_HINT.upper() in token_id.upper()
    )


def recover_quote_received_from_full_tx(root_hash: str, wallet: str, tx_hint: Optional[dict] = None) -> Tuple[Dict[str, float], str]:
    tx_full = tx_hint if isinstance(tx_hint, dict) else get_tx_details_cached(root_hash)
    if not tx_full:
        logger.info("TX DEBUG | root=%s stage=QUOTE_RECOVERY_FAILED reason=FULL_TX_FETCH_FAILED wallet=%s", root_hash, wallet)
        return {}, wallet

    _, full_received = get_wallet_flows_aggregated(tx_full, wallet)
    quote_received = {k: v for k, v in full_received.items() if is_quote_token(k) and v > 0}
    if quote_received:
        logger.info(
            "TX DEBUG | root=%s stage=QUOTE_RECOVERY_SUCCESS wallet=%s recovered_quote_received=%s",
            root_hash, wallet, quote_received
        )
        return quote_received, wallet

    best_wallet = wallet
    best_quote: Dict[str, float] = {}
    for candidate in pick_real_wallet_candidates(tx_full):
        candidate_sent, candidate_received = get_wallet_flows_aggregated(tx_full, candidate)
        candidate_woody_sent = candidate_sent.get(WOODY, 0.0)
        candidate_quote_received = {k: v for k, v in candidate_received.items() if is_quote_token(k) and v > 0}
        if candidate_woody_sent > 0 and sum(candidate_quote_received.values()) > sum(best_quote.values()):
            best_wallet = candidate
            best_quote = candidate_quote_received

    if best_quote:
        logger.info(
            "TX DEBUG | root=%s stage=QUOTE_RECOVERY_SUCCESS wallet=%s recovered_quote_received=%s inferred_wallet=%s",
            root_hash, wallet, best_quote, best_wallet
        )
        return best_quote, best_wallet

    logger.info(
        "TX DEBUG | root=%s stage=QUOTE_RECOVERY_FAILED reason=NO_QUOTE_IN_FULL_TX wallet=%s",
        root_hash, wallet
    )
    return {}, wallet


def token_usd_estimate(token: str, amount: float) -> float:
    if amount <= 0:
        return 0.0

    if token == WEGLD or symbol(token).upper() in {"WEGLD", "XEGLD", "EGLD"}:
        egld_usd = get_egld_usd()
        usd_value = amount * egld_usd
        if amount > 0 and usd_value > 0:
            logger.info(
                "PRICE_FALLBACK_USED | token=EGLD quote_amount=%.6f egld_usd=%.8f computed_usd=%.2f",
                amount,
                egld_usd,
                usd_value,
            )
        return usd_value

    if USDC_HINT.upper() in token.upper():
        return amount

    # rough fallback via pool reserve ratios if possible
    best = get_best_price()
    if best and token == WOODY:
        return amount * best["price_usd"]

    return 0.0


def classify_tx(tx: dict) -> Optional[Dict[str, Any]]:
    root_hash = tx.get("txHash") or tx.get("originalTxHash") or ""
    woody_present = tx_contains_token(tx, WOODY) or any(tx_contains_token(tx, lp_token) for lp_token in LP_TOKEN_IDS)
    if not woody_present:
        logger.info(
            "TX DEBUG | root=%s WOODY_PRESENT=false CLASSIFIED_AS=NONE SKIP_REASON=SKIP_NON_WOODY_TX",
            root_hash,
        )
        return None

    wallet = choose_wallet_by_woody_delta(tx)
    if not wallet:
        logger.info(
            "TX DEBUG | root=%s WOODY_PRESENT=true CLASSIFIED_AS=NONE SKIP_REASON=NO_REAL_WALLET",
            root_hash,
        )
        return None

    sent, received = get_wallet_flows_aggregated(tx, wallet)

    woody_sent = sent.get(WOODY, 0.0)
    woody_received = received.get(WOODY, 0.0)

    non_woody_sent = {k: v for k, v in sent.items() if k != WOODY and v > 0}
    non_woody_received = {k: v for k, v in received.items() if k != WOODY and v > 0}
    routed_intermediary_tokens = sorted(
        {
            token
            for token in set(non_woody_sent) | set(non_woody_received)
            if non_woody_sent.get(token, 0.0) > 0 or non_woody_received.get(token, 0.0) > 0
        }
    )
    for token in routed_intermediary_tokens:
        logger.info(
            "TX DEBUG | root=%s stage=ROUTED_INTERMEDIARY_ASSET wallet=%s token=%s sent=%s received=%s",
            root_hash,
            wallet,
            token,
            non_woody_sent.get(token, 0.0),
            non_woody_received.get(token, 0.0),
        )
    quote_sent = {k: v for k, v in non_woody_sent.items() if is_quote_token(k)}
    quote_received = {k: v for k, v in non_woody_received.items() if is_quote_token(k)}
    quote_sent_total = sum(quote_sent.values())
    quote_received_total = sum(quote_received.values())
    if woody_received > 0 and quote_sent_total <= 0:
        logger.info(
            "TX DEBUG | root=%s stage=QUOTE_RECOVERY reason=WOODY_RECEIVED_WITHOUT_QUOTE_SENT wallet=%s non_woody_sent=%s non_woody_received=%s",
            root_hash, wallet, non_woody_sent, non_woody_received
        )
        quote_sent = non_woody_sent
    if woody_sent > 0 and quote_received_total <= 0:
        logger.info(
            "TX DEBUG | root=%s stage=SELL_ENTER wallet=%s WOODY_SENT=%s QUOTE_RECEIVED=0 "
            "non_woody_sent=%s non_woody_received=%s reason=WOODY_SENT_WITHOUT_QUOTE_RECEIVED",
            root_hash, wallet, woody_sent, non_woody_sent, non_woody_received,
        )
        if not ROUTER_ADDRESS:
            logger.warning("TX DEBUG | root=%s stage=QUOTE_RECOVERY reason=ROUTER_ADDRESS_MISSING note=real_wallet_selection_may_be_inaccurate", root_hash)
        logger.info(
            "TX DEBUG | root=%s stage=SCR_QUOTE_ATTEMPT wallet=%s source=FULL_TX_REFETCH "
            "reason=SCR_OPS_EMPTY",
            root_hash, wallet,
        )
        recovered_quote, recovered_wallet = recover_quote_received_from_full_tx(root_hash, wallet, tx)
        if recovered_quote:
            quote_received = recovered_quote
            wallet = recovered_wallet
            quote_received_total = sum(quote_received.values())
            best_qt, best_qa = sorted(quote_received.items(), key=lambda x: x[1], reverse=True)[0]
            logger.info(
                "TX DEBUG | root=%s stage=SELL_RECOVERED_FROM_FULL_TX wallet=%s "
                "quote_token=%s quote_amount=%s quote_received_total=%s decision=SELL",
                root_hash, wallet, best_qt, best_qa, quote_received_total,
            )
        else:
            logger.info(
                "TX DEBUG | root=%s stage=SELL_QUOTE_NOT_FOUND wallet=%s "
                "WOODY_SENT=%s QUOTE_RECEIVED=0 decision=UNMATCHED_FLOW",
                root_hash, wallet, woody_sent,
            )
            quote_received = non_woody_received

    dex = detect_pool_dex(tx)

    def tx_text_blob() -> str:
        parts: List[str] = [
            str(tx.get("function") or ""),
            str(tx.get("action", {}).get("name") or ""),
            str(tx.get("action", {}).get("category") or ""),
            str(tx.get("data") or ""),
        ]
        for op in tx.get("operations") or []:
            parts.extend(
                [
                    str(op.get("action") or ""),
                    str(op.get("type") or ""),
                    str(op.get("identifier") or ""),
                    str(op.get("tokenIdentifier") or ""),
                ]
            )
        return " ".join(parts).lower()

    def liquidity_kind() -> Optional[str]:
        blob = tx_text_blob()
        has_add = any(k in blob for k in ["addliquidity", "add_liquidity", "add liquidity"])
        has_remove = any(k in blob for k in ["removeliquidity", "remove_liquidity", "remove liquidity"])
        has_lp_mint = any(k in blob for k in ["lp mint", "mintlp", "mint-lp", "mint_lp", "esdtlocalmint"])
        has_lp_burn = any(k in blob for k in ["lp burn", "burnlp", "burn-lp", "burn_lp", "esdtlocalburn"])
        egld_sent = sum(v for t, v in quote_sent.items() if symbol(t).upper() in {"WEGLD", "EGLD", "XEGLD"})
        egld_received = sum(v for t, v in quote_received.items() if symbol(t).upper() in {"WEGLD", "EGLD", "XEGLD"})
        lp_sent = sum(v for t, v in sent.items() if is_lp_token(t))
        lp_received = sum(v for t, v in received.items() if is_lp_token(t))
        quote_sent_any = sum(quote_sent.values())
        quote_received_any = sum(quote_received.values())

        if has_add or has_lp_mint or (woody_sent > 0 and quote_sent_any > 0 and lp_received > 0):
            return "LIQUIDITY_ADDED"
        if has_remove or has_lp_burn or (lp_sent > 0 and woody_received > 0 and quote_received_any > 0):
            return "LIQUIDITY_REMOVED"
        return None

    liquidity_type = liquidity_kind()
    if liquidity_type:
        if liquidity_type == "LIQUIDITY_ADDED":
            quote_flows = quote_sent
            woody_amount = woody_sent
        else:
            quote_flows = quote_received
            woody_amount = woody_received
        quote_token, quote_amount = ("", 0.0)
        if quote_flows:
            quote_token, quote_amount = sorted(quote_flows.items(), key=lambda x: x[1], reverse=True)[0]
        egld_amount = sum(amount for token, amount in quote_flows.items() if symbol(token).upper() in {"WEGLD", "EGLD", "XEGLD"})

        if woody_amount <= 0 or quote_amount <= 0:
            logger.info(
                "TX DEBUG | root=%s WOODY_PRESENT=true REAL_WALLET=%s WOODY_SENT=%s WOODY_RECEIVED=%s QUOTE_SENT=%s QUOTE_RECEIVED=%s CLASSIFIED_AS=NONE SKIP_REASON=INVALID_LIQUIDITY_SIDES",
                root_hash, wallet, woody_sent, woody_received, sum(quote_sent.values()), sum(quote_received.values())
            )
            return None

        detected = {
            "type": liquidity_type,
            "wallet": wallet,
            "woody_amount": woody_amount,
            "egld_amount": egld_amount,
            "quote_token": quote_token,
            "quote_amount": quote_amount,
            "dex": dex,
            "liquidity_pair": liquidity_pair_from_lp_flows(
                received if liquidity_type == "LIQUIDITY_ADDED" else sent),
            "root_hash": root_hash,
        }
        logger.info(
            "TX DEBUG | root=%s WOODY_PRESENT=true REAL_WALLET=%s WOODY_SENT=%s WOODY_RECEIVED=%s QUOTE_SENT=%s QUOTE_RECEIVED=%s CLASSIFIED_AS=%s SKIP_REASON=",
            root_hash, wallet, woody_sent, woody_received, sum(quote_sent.values()), sum(quote_received.values()), detected["type"]
        )
        return detected

    net_woody = woody_received - woody_sent
    logger.info(
        "TX DEBUG | root=%s stage=FINAL_WALLET_DELTA wallet=%s WOODY_SENT=%s WOODY_RECEIVED=%s NET_WOODY=%s",
        root_hash, wallet, woody_sent, woody_received, net_woody
    )
    quote_sent_total = sum(quote_sent.values())
    quote_received_total = sum(quote_received.values())
    net_quote = quote_received_total - quote_sent_total

    # A WOODY balance change alone is not proof of a trade. Require a quote
    # flow in the opposite direction, or evidence of a monitored DEX/router.
    has_opposing_quote_flow = (
        quote_sent_total > 0 if net_woody > 0 else quote_received_total > 0
    )
    if not has_opposing_quote_flow and dex == "Unknown":
        logger.info(
            "TX DEBUG | root=%s CLASSIFIED_AS=NONE "
            "SKIP_REASON=WOODY_TRANSFER_WITHOUT_QUOTE_OR_DEX",
            root_hash,
        )
        return None

    detected: Optional[Dict[str, Any]] = None

    if net_woody > 0:
        quote_token, quote_amount = ("", 0.0)
        if quote_sent:
            quote_token, quote_amount = sorted(quote_sent.items(), key=lambda x: x[1], reverse=True)[0]
        else:
            logger.info(
                "TX DEBUG | root=%s stage=ROUTED_QUOTE_OPTIONAL wallet=%s side=BUY quote_seen=false "
                "reason=QUOTE_NOT_VISIBLE_IN_FINAL_WALLET_FLOWS",
                root_hash, wallet
            )
        usd_value = max(
            token_usd_estimate(quote_token, quote_amount),
            token_usd_estimate(WOODY, net_woody),
        )
        detected = {
            "type": "BUY",
            "wallet": wallet,
            "woody_amount": net_woody,
            "quote_token": quote_token,
            "quote_amount": quote_amount,
            "swap_usd_value": usd_value,
            "dex": dex,
            "root_hash": root_hash,
        }
        logger.info(
            "TX DEBUG | root=%s stage=FINAL_BUY_CLASSIFIED wallet=%s net_woody=%s routed_assets=%s",
            root_hash, wallet, net_woody, routed_intermediary_tokens
        )
        if not quote_token:
            logger.info(
                "TX DEBUG | root=%s stage=CLASSIFIED_WITHOUT_QUOTE wallet=%s side=BUY net_woody=%s",
                root_hash, wallet, net_woody
            )
    elif net_woody < 0:
        quote_token, quote_amount = ("", 0.0)
        if quote_received:
            quote_token, quote_amount = sorted(quote_received.items(), key=lambda x: x[1], reverse=True)[0]
        else:
            logger.info(
                "TX DEBUG | root=%s stage=ROUTED_QUOTE_OPTIONAL wallet=%s side=SELL quote_seen=false "
                "reason=QUOTE_NOT_VISIBLE_IN_FINAL_WALLET_FLOWS",
                root_hash, wallet
            )
        usd_value = max(
            token_usd_estimate(quote_token, quote_amount),
            token_usd_estimate(WOODY, abs(net_woody)),
        )
        detected = {
            "type": "SELL",
            "wallet": wallet,
            "woody_amount": abs(net_woody),
            "quote_token": quote_token,
            "quote_amount": quote_amount,
            "swap_usd_value": usd_value,
            "dex": dex,
            "root_hash": root_hash,
        }
        logger.info(
            "TX DEBUG | root=%s stage=FINAL_SELL_CLASSIFIED wallet=%s net_woody=%s routed_assets=%s",
            root_hash, wallet, net_woody, routed_intermediary_tokens
        )
        if not quote_token:
            logger.info(
                "TX DEBUG | root=%s stage=CLASSIFIED_WITHOUT_QUOTE wallet=%s side=SELL net_woody=%s",
                root_hash, wallet, net_woody
            )

    logger.info(
        "TX DEBUG | root=%s WOODY_PRESENT=true REAL_WALLET=%s WOODY_SENT=%s WOODY_RECEIVED=%s QUOTE_SENT=%s QUOTE_RECEIVED=%s NET_WOODY=%s NET_QUOTE=%s DEX=%s CLASSIFIED_AS=%s SKIP_REASON=%s SENT=%s RECEIVED=%s",
        root_hash, wallet, woody_sent, woody_received, quote_sent_total, quote_received_total,
        net_woody, net_quote, dex,
        detected.get("type") if detected else "NONE",
        "" if detected else "UNMATCHED_FLOW",
        sent, received
    )
    return detected


def _is_egld_quote(parsed: Dict[str, Any]) -> bool:
    token = str(parsed.get("quote_token") or "").strip().upper()
    return token in {"EGLD", "WEGLD"} or token.startswith("WEGLD-")


def _alert_amount(parsed: Dict[str, Any]) -> float:
    """Use native EGLD amount for EGLD/WEGLD trades; USD for other quote tokens."""
    if _is_egld_quote(parsed):
        return safe_float(parsed.get("quote_amount", 0.0))
    return safe_float(parsed.get("swap_usd_value", 0.0))


def _alert_thresholds(parsed: Dict[str, Any]) -> Tuple[float, float, float, float]:
    if _is_egld_quote(parsed):
        return MIN_ALERT_EGLD, BIG_ALERT_EGLD, WHALE_ALERT_EGLD, SUPER_WHALE_ALERT_EGLD
    return MIN_ALERT_USD, BIG_ALERT_USD, WHALE_ALERT_USD, SUPER_WHALE_ALERT_USD


def _alert_level(parsed: Dict[str, Any]) -> str:
    amount = _alert_amount(parsed)
    minimum, big, whale, super_whale = _alert_thresholds(parsed)
    if amount >= super_whale:
        return "SUPER_WHALE"
    if amount >= whale:
        return "WHALE"
    if amount >= big:
        return "BIG"
    if amount >= minimum:
        return "NORMAL"
    return "BELOW_MIN"


def _alert_threshold_met(parsed: Dict[str, Any]) -> bool:
    return _alert_level(parsed) != "BELOW_MIN"


def choose_title(parsed: Dict[str, Any]) -> str:
    tx_type = parsed.get("type", "")
    if tx_type == "LIQUIDITY_ADDED":
        return "💧 *LIQUIDITY ADDED*"
    if tx_type == "LIQUIDITY_REMOVED":
        return "💧 *LIQUIDITY REMOVED*"

    level = _alert_level(parsed)
    if level in {"BIG", "WHALE", "SUPER_WHALE"}:
        return f"{'🚀' if tx_type == 'BUY' else '💥'} *{level.replace('_', ' ')} {tx_type}*"
    return f"{'🟢' if tx_type == 'BUY' else '🔴'} *{tx_type}*"


def choose_image(parsed: Dict[str, Any]) -> str:
    tx_type = parsed.get("type", "")
    level = _alert_level(parsed)

    if tx_type in {"LIQUIDITY_ADDED", "LIQUIDITY_REMOVED"}:
        candidates = [LIQUIDITY_IMAGE, BANNER_IMAGE]
    elif tx_type == "BUY":
        if level == "SUPER_WHALE":
            candidates = [SUPER_WHALE_IMAGE, WHALE_BUY_IMAGE, BIG_BUY_IMAGE, BUY_IMAGE, BANNER_IMAGE]
        elif level == "WHALE":
            candidates = [WHALE_BUY_IMAGE, BIG_BUY_IMAGE, BUY_IMAGE, BANNER_IMAGE]
        elif level == "BIG":
            candidates = [BIG_BUY_IMAGE, BUY_IMAGE, BANNER_IMAGE]
        else:
            candidates = [BUY_IMAGE, BANNER_IMAGE]
    elif level in {"BIG", "WHALE", "SUPER_WHALE"}:
        candidates = [BIG_SELL_IMAGE, SELL_IMAGE, BANNER_IMAGE]
    else:
        candidates = [SELL_IMAGE, BANNER_IMAGE]

    for candidate in candidates:
        if file_exists(candidate):
            return candidate
    return ""


def build_message(parsed: Dict[str, Any]) -> str:
    explorer = f"https://explorer.multiversx.com/transactions/{parsed['root_hash']}"
    best = get_best_price()
    now_utc = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())

    price_line = ""
    if best:
        price_line = f"📊 Market: {best['price_egld']:.12f} EGLD (${best['price_usd']:.8f})\n"
    tx_type = parsed.get("type", "")
    if tx_type in {"LIQUIDITY_ADDED", "LIQUIDITY_REMOVED"}:
        return (
            "🪶 *WOODY Monitor V2*\n"
            f"{choose_title(parsed)}\n\n"
            f"💱 *Quote:* `{safe_float(parsed.get('quote_amount', parsed.get('egld_amount', 0.0))):,.6f} {symbol(parsed.get('quote_token') or 'EGLD')}`\n"
            f"🪶 *WOODY:* `{safe_float(parsed.get('woody_amount', 0.0)):,.4f}`\n"
            f"🏦 *Pool:* `{parsed.get('liquidity_pair') or parsed.get('dex', 'Unknown')}`\n"
            f"👤 *Wallet:* `{short_wallet(parsed.get('wallet', ''))}`\n"
            f"🔗 [Open in Explorer]({explorer})"
        )
    confidence = str(parsed.get("usd_confidence", "high")).upper()

    return (
        "🪶 *WOODY Monitor V2*\n"
        f"{choose_title(parsed)}\n\n"
        f"💲 *Value:* `${parsed['swap_usd_value']:,.2f}`\n"
        f"🧭 *USD Confidence:* `{confidence}`\n"
        f"🪶 *Amount:* `{parsed['woody_amount']:,.4f} WOODY`\n"
        f"💱 *Quote:* `{parsed['quote_amount']:,.4f} {symbol(parsed['quote_token'])}`\n"
        f"👤 *Wallet:* `{short_wallet(parsed['wallet'])}`\n"
        f"🏦 *DEX:* `{parsed['dex']}`\n"
        f"🕒 *Time:* `{now_utc}`\n"
        f"{price_line}"
        f"🔗 [Open in Explorer]({explorer})"
    )

# =========================================================
# ROOT QUEUE + WEBSOCKET
# =========================================================
def add_root(root_hash: str) -> None:
    if not root_hash:
        return
    if root_hash in ROOT_PROCESSED:
        logger.debug("add_root | root=%s already processed, skipping", root_hash)
        return

    item = ROOT_PENDING.get(root_hash)
    if item:
        item["updated"] = time.time()
        logger.debug("add_root | root=%s updated timestamp (already pending)", root_hash)
    else:
        ROOT_PENDING[root_hash] = {
            "created": time.time(),
            "updated": time.time(),
        }
        logger.info("add_root | root=%s added to ROOT_PENDING (queue size=%s)", root_hash, len(ROOT_PENDING))


async def _send_subscriptions(sio: socketio.AsyncClient) -> None:
    """Subscribe to WOODY and pool addresses within the server's 10-slot limit.

    LP mint/burn transactions involve a pool address. Subscribing to each LP
    token as well would exceed the socket server's per-client limit and cause
    silent subscription rejections.
    """
    logger.info("WS SUBSCRIBE | Sending token subscription for %s", WOODY)
    try:
        await sio.emit("subscribeCustomTransfers", {"token": WOODY})
        logger.info("WS SUBSCRIBE | Token subscription sent for %s", WOODY)
    except Exception as exc:
        logger.warning("WS SUBSCRIBE | Token subscription failed for %s -> %s", WOODY, exc)

    for pool in list(WATCHED_POOLS)[:9]:
        logger.info("WS SUBSCRIBE | Sending address subscription for pool %s", pool)
        try:
            await sio.emit("subscribeCustomTransfers", {"address": pool})
            logger.info("WS SUBSCRIBE | Address subscription sent for pool %s", pool)
        except Exception as exc:
            logger.warning("WS SUBSCRIBE | Address subscription failed for pool %s -> %s", pool, exc)

    if len(WATCHED_POOLS) > 9:
        logger.warning("WS SUBSCRIBE | %s pool addresses exceed the remaining 9 subscription slots", len(WATCHED_POOLS))


def _extract_root_hashes(data: Any) -> List[str]:
    """Extract root/tx hashes from any customTransfers payload shape.

    The MultiversX WebSocket API may deliver events as:
      - A list of transfer objects directly
      - A dict with a ``transfers`` key containing a list
      - A single transfer object (dict without a ``transfers`` key)
    """
    hashes: List[str] = []

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if "transfers" in data:
            items = data.get("transfers") or []
            if not isinstance(items, list):
                items = [items] if items else []
        else:
            # Single transfer object delivered directly
            items = [data]
    else:
        logger.warning("WS EVENT | Unexpected payload type: %s", type(data).__name__)
        return hashes

    for transfer in items:
        if not isinstance(transfer, dict):
            continue
        root_hash = str(
            transfer.get("originalTxHash")
            or transfer.get("txHash")
            or transfer.get("hash")
            or ""
        )
        if root_hash:
            hashes.append(root_hash)

    return hashes


async def ws_connect_loop(stop_event: asyncio.Event) -> None:
    global WS_CONNECTED
    while not stop_event.is_set():
        sio = socketio.AsyncClient(
            reconnection=True,
            reconnection_attempts=0,
            logger=False,
            engineio_logger=False,
        )

        @sio.event
        async def connect():
            global WS_CONNECTED
            WS_CONNECTED = True
            logger.info("WS EVENT | connect fired — WebSocket connected to %s", WS_URL)
            # Small yield so the socket handshake fully settles before emitting
            await asyncio.sleep(0.1)
            await _send_subscriptions(sio)

        @sio.event
        async def disconnect():
            global WS_CONNECTED
            WS_CONNECTED = False
            logger.warning("WS EVENT | disconnect fired — WebSocket disconnected")

        # Primary event name used by the MultiversX socket-api
        @sio.on("customTransfers")
        async def on_custom_transfers(data):
            logger.info("WS EVENT | customTransfers received — payload type=%s", type(data).__name__)
            hashes = _extract_root_hashes(data)
            logger.info("WS EVENT | customTransfers extracted %s root hash(es): %s", len(hashes), hashes)
            for root_hash in hashes:
                add_root(root_hash)

        # Legacy / alternative event name — kept for compatibility
        @sio.on("customTransferUpdate")
        async def on_custom_transfer_update(data):
            logger.info("WS EVENT | customTransferUpdate received — payload type=%s", type(data).__name__)
            hashes = _extract_root_hashes(data)
            logger.info("WS EVENT | customTransferUpdate extracted %s root hash(es): %s", len(hashes), hashes)
            for root_hash in hashes:
                add_root(root_hash)

        @sio.on("error")
        async def on_subscription_error(data):
            # The socket server reports subscription failures through this event,
            # even when emit() itself succeeds. Keep the diagnostic bounded.
            logger.warning("WS SUBSCRIPTION ERROR | payload=%s", str(data)[:500])

        # Catch-all to surface any unexpected event names from the API
        @sio.on("*")
        async def on_any_event(event, data):
            if event in {"connect", "disconnect", "customTransfers", "customTransferUpdate", "error"}:
                return
            logger.info("WS EVENT | unhandled event=%s payload_type=%s", event, type(data).__name__)

        try:
            logger.info("WS CONNECT | Connecting to %s (path=/ws/subscription)", WS_URL)
            await sio.connect(WS_URL, socketio_path="/ws/subscription", transports=["websocket"])
            logger.info("WS CONNECT | sio.connect() returned — waiting for events")
            while not stop_event.is_set():
                await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            WS_CONNECTED = False
            break
        except Exception as exc:
            WS_CONNECTED = False
            logger.warning("WS CONNECT | Loop error -> %s", exc)
            if not stop_event.is_set():
                logger.info("WS CONNECT | Reconnecting in %ss...", WS_RECONNECT_DELAY)
                await asyncio.sleep(WS_RECONNECT_DELAY)
        finally:
            try:
                if sio.connected:
                    await sio.disconnect()
            except Exception as exc:
                logger.debug("WS CONNECT | Disconnect cleanup error: %s", exc)
            WS_CONNECTED = False

# =========================================================
# JOBS
# =========================================================
async def process_pending_roots(context: ContextTypes.DEFAULT_TYPE) -> None:
    global PROCESS_PENDING_LOCK
    if PROCESS_PENDING_LOCK is None:
        PROCESS_PENDING_LOCK = asyncio.Lock()
    if PROCESS_PENDING_LOCK.locked():
        logger.info("PROCESS ROOT | previous run still in progress - skipping this tick")
        return

    async with PROCESS_PENDING_LOCK:
        await _process_pending_roots_inner(context)


async def _process_pending_roots_inner(context: ContextTypes.DEFAULT_TYPE) -> None:
    now = time.time()
    to_delete: List[str] = []
    ready_roots: List[Tuple[str, Dict[str, Any], float]] = []

    for root_hash, data in list(ROOT_PENDING.items()):
        age = now - safe_float(data.get("created", now))
        idle = now - safe_float(data.get("updated", now))

        if idle < ROOT_SETTLE_SECONDS and age < ROOT_MAX_AGE_SECONDS:
            continue
        if root_hash in ROOT_IN_PROGRESS:
            logger.debug("PROCESS ROOT | root=%s already in progress, skipping duplicate run", root_hash)
            continue
        ready_roots.append((root_hash, data, age))

    ready_roots.sort(key=lambda item: safe_float(item[1].get("created", now)))
    if not ready_roots:
        return

    unique_ready: List[Tuple[str, Dict[str, Any], float]] = []
    seen_roots: Set[str] = set()
    for root_hash, data, age in ready_roots:
        if root_hash in seen_roots:
            logger.debug("PROCESS ROOT | root=%s duplicate candidate skipped in same tick", root_hash)
            continue
        seen_roots.add(root_hash)
        unique_ready.append((root_hash, data, age))

    semaphore = asyncio.Semaphore(ROOT_PROCESSING_CONCURRENCY)

    async def process_one(root_hash: str, age: float) -> Optional[str]:
        global LAST_TX_PROCESSED, LAST_ROOT_PROCESSED_AT, LAST_WOODY_TX_AT
        async with semaphore:
            ROOT_IN_PROGRESS.add(root_hash)
            try:
                tx = await asyncio.to_thread(get_tx_details_cached, root_hash)
                if not tx:
                    if age >= ROOT_MAX_AGE_SECONDS:
                        logger.warning("No tx details fetched for root %s (expired, dropping)", root_hash)
                        ROOT_PROCESSED.add(root_hash)
                        return root_hash
                    logger.info("No tx details yet for root %s (will retry)", root_hash)
                    return None

                logger.info("PROCESS ROOT | root=%s age=%.1fs — classifying tx", root_hash, age)
                parsed = classify_tx(tx)
                if parsed:
                    logger.info(
                        "PROCESS ROOT | root=%s classified type=%s wallet=%s woody=%.4f usd=%.2f dex=%s",
                        root_hash,
                        parsed.get("type"),
                        parsed.get("wallet"),
                        safe_float(parsed.get("woody_amount")),
                        safe_float(parsed.get("swap_usd_value")),
                        parsed.get("dex"),
                    )
                    update_volume_state(parsed)
                    message = build_message(parsed)
                    update_last_alert(parsed, message)
                else:
                    logger.info("PROCESS ROOT | root=%s classified as None (no alert)", root_hash)

                if parsed and (
                    parsed.get("type") in {"LIQUIDITY_ADDED", "LIQUIDITY_REMOVED"}
                    or _alert_threshold_met(parsed)
                ):
                    logger.info(
                        "ALERT DISPATCH | root=%s type=%s usd=%.2f targets=%s",
                        root_hash, parsed["type"], safe_float(parsed.get("swap_usd_value")),
                        chat_targets(),
                    )
                    attempted, accepted = await send_alert_to_targets(context, choose_image(parsed), message)
                    if not attempted:
                        outcome = "SKIP | reason=NO_TARGETS"
                    elif not accepted:
                        outcome = "FAILED | reason=TELEGRAM_REJECTED_OR_UNCONFIRMED"
                    elif accepted < attempted:
                        outcome = "PARTIAL"
                    else:
                        outcome = "SENT"
                    logger.info(
                        "ALERT %s | root=%s type=%s attempted=%d accepted=%d",
                        outcome, root_hash, parsed["type"], attempted, accepted,
                    )
                elif parsed:
                    logger.info(
                        "ALERT SKIP | root=%s type=%s amount=%.4f threshold=%.4f quote=%s usd=%.2f",
                        root_hash,
                        parsed.get("type"),
                        _alert_amount(parsed),
                        _alert_thresholds(parsed)[0],
                        parsed.get("quote_token"),
                        safe_float(parsed.get("swap_usd_value")),
                    )
                else:
                    logger.info("ALERT SKIP | root=%s no parseable swap detected", root_hash)

                ROOT_PROCESSED.add(root_hash)
                LAST_TX_PROCESSED = root_hash
                LAST_ROOT_PROCESSED_AT = int(time.time())
                if parsed and parsed.get("type") in {"BUY", "SELL"}:
                    LAST_WOODY_TX_AT = LAST_ROOT_PROCESSED_AT
                return root_hash
            finally:
                ROOT_IN_PROGRESS.discard(root_hash)

    results = await asyncio.gather(*(process_one(root_hash, age) for root_hash, _data, age in unique_ready))
    to_delete.extend([root_hash for root_hash in results if root_hash])

    for root_hash in to_delete:
        ROOT_PENDING.pop(root_hash, None)

    if len(ROOT_PROCESSED) > 20000:
        ROOT_PROCESSED.clear()


async def check_holders(context: ContextTypes.DEFAULT_TYPE) -> None:
    global LAST_HOLDERS_COUNT, PENDING_HOLDER_VALUE

    current = get_holders_count()
    if current is None:
        return

    if LAST_HOLDERS_COUNT is None:
        LAST_HOLDERS_COUNT = current
        return

    if current > LAST_HOLDERS_COUNT:
        if PENDING_HOLDER_VALUE is None:
            PENDING_HOLDER_VALUE = current
            return

        if current == PENDING_HOLDER_VALUE:
            diff = current - LAST_HOLDERS_COUNT
            caption = (
                f"👤 WOODY NEW HOLDER\n\n"
                f"Added holders: +{diff}\n"
                f"Total holders: {current}"
            )
            await send_alert_to_targets(context, NEW_HOLDER_IMAGE, caption)
            LAST_HOLDERS_COUNT = current
            PENDING_HOLDER_VALUE = None
    else:
        PENDING_HOLDER_VALUE = None

async def _reply_markdown_or_plain(message: Any, text: str) -> None:
    """Preserve a reply when Telegram cannot parse dynamic Markdown content."""
    try:
        await message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except BadRequest as exc:
        if "parse entities" not in str(exc).lower():
            raise
        logger.warning("TELEGRAM_MARKDOWN_FALLBACK | returning plain text")
        await message.reply_text(text)


async def reply_markdown_chunks_to_message(message: Any, text: str, max_chars: int = 3800) -> None:
    if not message:
        return
    chunk_lines: List[str] = []
    chunk_len = 0
    for line in text.splitlines():
        projected = chunk_len + len(line) + 1
        if chunk_lines and projected > max_chars:
            await _reply_markdown_or_plain(message, "\n".join(chunk_lines))
            chunk_lines = []
            chunk_len = 0
        chunk_lines.append(line)
        chunk_len += len(line) + 1
    if chunk_lines:
        await _reply_markdown_or_plain(message, "\n".join(chunk_lines))


async def reply_markdown_chunks(update: Update, text: str, max_chars: int = 3800) -> None:
    await reply_markdown_chunks_to_message(update.message, text, max_chars)


# =========================================================
# COMMANDS
# =========================================================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    await send_start_menu(chat.id, context, chat.type if chat else None, user.id if user else None)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    await send_start_menu(chat.id, context, chat.type if chat else None, user.id if user else None)


async def monitor_health_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fast private, local-only health snapshot; never blocks on remote APIs."""
    if (not update.message or not update.effective_chat
            or update.effective_chat.type != "private"
            or not is_admin_user(update.effective_user.id if update.effective_user else None)):
        return
    from core.hatom_liquidations import _STATE as hatom_state, _enabled as hatom_enabled
    from core.xoxno_lending_watch import _STATS as xoxno_stats, enabled as xoxno_enabled
    message = (
        "🩺 WOODY Monitor — LIVE HEALTH\n"
        f"WebSocket connected: {'YES' if WS_CONNECTED else 'NO'}\n"
        f"Event worker running: {'YES' if WS_TASK and not WS_TASK.done() else 'NO'}\n"
        f"Pending blockchain roots: {len(ROOT_PENDING)}\n"
        f"MultiversX API success/fail: {API_OK_COUNT}/{API_FAIL_COUNT}\n"
        f"Hatom enabled: {'YES' if hatom_enabled() else 'NO'}\n"
        f"Hatom last scan: {hatom_state.get('last_poll') or 'never'}\n"
        f"Hatom last error: {hatom_state.get('last_error') or 'none'}\n"
        f"XOXNO enabled: {'YES' if xoxno_enabled() else 'NO'}\n"
        f"XOXNO last scan: {xoxno_stats.get('last_poll') or 'never'}\n"
        f"XOXNO API candidates: {xoxno_stats.get('api_candidates', 0)}\n"
        f"XOXNO confirmed: {xoxno_stats.get('confirmed', 0)}\n"
        f"XOXNO last error: {xoxno_stats.get('last_error') or 'none'}\n"
        "Read-only status. No transaction sent."
    )
    await update.message.reply_text(message)


async def telegram_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log actionable exception type/location without exposing Telegram token URLs."""
    exc = context.error
    frames = traceback.extract_tb(exc.__traceback__) if exc else []
    last = frames[-1] if frames else None
    where = f"{os.path.basename(last.filename)}:{last.lineno}" if last else "unknown"
    logger.error("TELEGRAM_HANDLER_ERROR | type=%s | at=%s",
                 type(exc).__name__ if exc else "Unknown", where)
    if isinstance(update, Update) and update.effective_chat and update.effective_message:
        if update.effective_chat.type == "private":
            try:
                await update.effective_message.reply_text(
                    "⚠️ Comanda nu a putut fi finalizată. Încearcă din nou. "
                    "Pentru diagnostic, folosește /monitor_health."
                )
            except Exception as send_error:
                logger.warning("TELEGRAM_ERROR_RESPONSE_FAILED | type=%s",
                               type(send_error).__name__)


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.info("STATUS_COMMAND_USED | user=%s chat=%s", update.effective_user.id if update.effective_user else "?", update.effective_chat.id if update.effective_chat else "?")
    is_public = is_public_menu_context(update.effective_chat.type if update.effective_chat else None, update.effective_user.id if update.effective_user else None)
    text = await asyncio.to_thread(get_ai_status_text, is_public)
    if update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def price_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_price_text), parse_mode=ParseMode.MARKDOWN)


async def liquidity_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_liquidity_text), parse_mode=ParseMode.MARKDOWN)


async def holders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        holders = await asyncio.to_thread(get_holders_count)
        await update.message.reply_text(
            f"👥 *WOODY Holders*\n\nCurrent holders: *{holders or 'N/A'}*",
            parse_mode=ParseMode.MARKDOWN,
        )


async def snapshot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await reply_markdown_chunks(update, await asyncio.to_thread(format_snapshot_report))


async def pools_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await reply_markdown_chunks(update, await asyncio.to_thread(format_pools_report))


async def lp_holders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_markdown_chunks(update, await asyncio.to_thread(get_lp_holders_text))


async def lp_leaderboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    month_key = str(context.args[0]) if context.args else None
    await reply_markdown_chunks(update, await asyncio.to_thread(get_lp_leaderboard_display_text, month_key))


async def lp_snapshots_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = [str(arg).lower() for arg in (context.args or [])]
    reports = {(): get_lp_snapshots_text, ("daily",): get_daily_lp_snapshots_text,
               ("christmas",): get_christmas_lp_final_text}
    report = reports.get(tuple(args))
    if report is None:
        if update.message:
            await update.message.reply_text("Usage: /lp_snapshots [daily|christmas]")
        return
    await reply_markdown_chunks(update, await asyncio.to_thread(report))


async def lp_snapshot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user_id = update.effective_user.id if update.effective_user else None
    if not is_admin_user(user_id):
        await update.message.reply_text("🔒 This command is available only for admin.")
        logger.info("LP_SNAPSHOT_DENIED | user=%s chat=%s", user_id or "?", update.effective_chat.id if update.effective_chat else "?")
        return

    result = await asyncio.to_thread(save_global_usd_snapshot, True)
    if not result.get("ok"):
        await update.message.reply_text(f"⚠️ LP snapshot could not be saved: {result.get('reason', 'unknown error')}")
        return

    if result.get("skipped"):
        await update.message.reply_text(f"📸 Snapshot already saved for {result.get('date')}.")
        return
    await update.message.reply_text(
        f"📸 Global USD snapshot saved: {len(REWARD_LP_POOLS)}/{len(REWARD_LP_POOLS)} pools · "
        f"{fmt_usd(result.get('snapshot', {}).get('total_eligible_usd'))}"
    )


async def lp_rewards_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    args = context.args or []
    month_key = str(args[1]) if len(args) == 2 else None
    if not args or len(args) > 2 or (month_key and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month_key)):
        await update.message.reply_text("Usage: /lp_rewards EGLD [YYYY-MM]")
        return
    reward_pool = safe_float(str(args[0]).replace(",", "."))
    if not math.isfinite(reward_pool) or reward_pool <= 0:
        await update.message.reply_text("Please provide a positive EGLD amount, for example: /lp_rewards 5")
        return
    await reply_markdown_chunks(update, await asyncio.to_thread(get_lp_rewards_text, reward_pool, month_key))


async def lp_export_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    args = context.args or []
    month_key = str(args[0]) if args else None
    if len(args) > 2 or (month_key and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month_key)):
        await update.message.reply_text("Usage: /lp_export [YYYY-MM] [EGLD]")
        return
    amount = safe_float(str(args[1]).replace(",", ".")) if len(args) == 2 else None
    try:
        content, filename = await asyncio.to_thread(build_lp_export_csv, amount, month_key)
    except ValueError as exc:
        await update.message.reply_text(f"⚠️ {exc}")
        return
    bio = BytesIO(content)
    bio.name = filename
    await update.message.reply_document(
        document=InputFile(bio, filename=filename),
        caption="Global monthly LP reward CSV (estimated USD weights). No EGLD was sent automatically.",
    )


async def chart_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(f"📊 Chart: {CHART_URL}")


async def buy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            f"🟢 xExchange:\n{BUY_XEXCHANGE_URL}\n\n🟢 OneDex:\n{BUY_ONEDEX_URL}\n\n🟢 JEX:\n{BUY_JEX_URL}"
        )


async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_market_summary_text), parse_mode=ParseMode.MARKDOWN)


async def analysis_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_ai_analysis_text), parse_mode=ParseMode.MARKDOWN)


async def pulse_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_market_pulse_text), parse_mode=ParseMode.MARKDOWN)


async def risk_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_risk_radar_text), parse_mode=ParseMode.MARKDOWN)


async def wallets_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if is_public_menu_context(update.effective_chat.type if update.effective_chat else None, update.effective_user.id if update.effective_user else None):
        return
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_wallet_intelligence_text), parse_mode=ParseMode.MARKDOWN)




async def accumulation_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if is_public_menu_context(update.effective_chat.type if update.effective_chat else None, update.effective_user.id if update.effective_user else None):
        return
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_accumulation_detection_text), parse_mode=ParseMode.MARKDOWN)

async def fakepump_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if is_public_menu_context(update.effective_chat.type if update.effective_chat else None, update.effective_user.id if update.effective_user else None):
        return
    if update.message:
        await update.message.reply_text(await asyncio.to_thread(get_fake_pump_detection_text), parse_mode=ParseMode.MARKDOWN)


async def diagnostics_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if is_public_menu_context(update.effective_chat.type if update.effective_chat else None, update.effective_user.id if update.effective_user else None):
        return
    if update.message:
        text = await asyncio.to_thread(get_diagnostics_text)
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(f"Chat ID: {update.effective_chat.id}")


async def testalert_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    caption = "🧪 WOODY TEST ALERT\n\nIf you received this, alerts work correctly."
    await send_alert_to_targets(context, BUY_IMAGE, caption)
    if update.message:
        await update.message.reply_text("Test alert sent.")


async def menu_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return

    await query.answer()
    logger.info(
        "BUTTON PRESS | data=%s user=%s chat=%s",
        query.data, query.from_user.id if query.from_user else "?", query.message.chat_id if query.message else "?"
    )

    chat_type = query.message.chat.type if query.message and query.message.chat else None
    is_public = is_public_menu_context(chat_type, query.from_user.id if query.from_user else None)
    if query.data == "menu_market":
        await query.message.edit_reply_markup(reply_markup=market_menu_keyboard(is_public))
        return
    if query.data == "menu_lp":
        await query.message.edit_reply_markup(reply_markup=lp_menu_keyboard())
        return
    if query.data == "menu_ai":
        await query.message.edit_reply_markup(reply_markup=ai_menu_keyboard())
        return
    if query.data == "menu_admin":
        if is_public:
            return
        await query.message.edit_reply_markup(reply_markup=admin_menu_keyboard())
        return
    if query.data == "menu_back":
        await query.message.edit_reply_markup(reply_markup=public_menu_keyboard() if is_public else main_menu_keyboard())
        return

    if query.data == "price":
        await query.message.reply_text(await asyncio.to_thread(get_price_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "liquidity":
        await query.message.reply_text(await asyncio.to_thread(get_liquidity_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "holders":
        await query.message.reply_text(
            f"👥 *WOODY Holders*\n\nCurrent holders: *{get_holders_count() or 'N/A'}*",
            parse_mode=ParseMode.MARKDOWN,
        )
    elif query.data == "top_holders":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_top_holders_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "last_buy":
        await query.message.reply_text(get_last_trade_text("BUY"), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "last_sell":
        await query.message.reply_text(get_last_trade_text("SELL"), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "volume_24h":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_volume_24h_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "top_volume":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_top_volume_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "pools":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_pools_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "lp_holders":
        await reply_markdown_chunks_to_message(query.message, await asyncio.to_thread(get_lp_holders_text))
    elif query.data == "lp_leaderboard":
        await reply_markdown_chunks_to_message(query.message, await asyncio.to_thread(get_lp_leaderboard_display_text))
    elif query.data == "lp_snapshots":
        await reply_markdown_chunks_to_message(query.message, await asyncio.to_thread(get_lp_snapshots_text))
    elif query.data == "lp_rewards":
        await query.message.reply_text(await asyncio.to_thread(get_lp_rewards_help_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "lp_export":
        content, filename = await asyncio.to_thread(build_lp_export_csv)
        bio = BytesIO(content)
        bio.name = filename
        await query.message.reply_document(
            document=InputFile(bio, filename=filename),
            caption="WOODY/EGLD LP monthly reward CSV. No EGLD was sent automatically.",
        )
    elif query.data in {"bot_status", "ai_status"}:
        is_public = is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None)
        logger.info("AI_STATUS_BUTTON_USED | user=%s chat=%s public=%s", query.from_user.id if query.from_user else "?", query.message.chat_id if query.message else "?", is_public)
        await query.message.reply_text(await asyncio.to_thread(get_ai_status_text, is_public), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "hatom_watch":
        if is_public:
            return
        from core.hatom_liquidations import status_text as hatom_status_text
        await query.message.reply_text(hatom_status_text())
    elif query.data == "diagnostics":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_diagnostics_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "wallet_intelligence":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_wallet_intelligence_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "accumulation_detection":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_accumulation_detection_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "market_summary":
        await query.message.reply_text(await asyncio.to_thread(get_market_summary_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "ai_analysis":
        await query.message.reply_text(await asyncio.to_thread(get_ai_analysis_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "market_context":
        await query.message.reply_text(await asyncio.to_thread(get_market_context_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "ai_recommendation":
        is_public = is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None)
        await query.message.reply_text(await asyncio.to_thread(get_ai_recommendation_text, is_public), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "risk_radar":
        await query.message.reply_text(await asyncio.to_thread(get_risk_radar_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "market_pulse":
        await query.message.reply_text(await asyncio.to_thread(get_market_pulse_text), parse_mode=ParseMode.MARKDOWN)
    elif query.data == "fake_pump_detection":
        if is_public_menu_context(query.message.chat.type if query.message and query.message.chat else None, query.from_user.id if query.from_user else None):
            return
        await query.message.reply_text(await asyncio.to_thread(get_fake_pump_detection_text), parse_mode=ParseMode.MARKDOWN)
    else:
        logger.warning("Unhandled callback_data=%s", query.data)


async def community_welcome_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not ENABLE_COMMUNITY_WELCOME:
        return
    chat = update.effective_chat
    message = update.effective_message
    if not chat or chat.type not in {"group", "supergroup"} or not message:
        return
    new_members = [
        member for member in (message.new_chat_members or [])
        if not member.is_bot
    ]
    if not new_members:
        return

    names = [member.full_name.strip() or "new member" for member in new_members]
    shown_names = names[:10]
    if len(names) > len(shown_names):
        shown_names.append(f"and {len(names) - len(shown_names)} more")
    joined = ", ".join(shown_names)
    verb = "has joined" if len(names) == 1 else "have joined"
    await message.reply_text(
        f"🎉 Welcome to the WOODY community, {joined} {verb}! 🌲\n"
        "Use /start to explore the bot's live WOODY tools and updates."
    )


async def morning_market_brief_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    if not ENABLE_MORNING_BRIEF or not MORNING_BRIEF_CHAT_ID:
        logger.info("MORNING_MARKET_BRIEF_SKIPPED | disabled or group chat ID missing")
        return
    try:
        report = await asyncio.to_thread(build_morning_market_report_text)
        await context.bot.send_message(
            chat_id=MORNING_BRIEF_CHAT_ID,
            text=report,
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
        )
        logger.info("MORNING_MARKET_BRIEF_SENT | chat=%s", MORNING_BRIEF_CHAT_ID)
    except Exception:
        logger.exception("MORNING_MARKET_BRIEF_FAILED")


def register_morning_market_brief(job_queue: Any) -> bool:
    if not ENABLE_MORNING_BRIEF:
        logger.info("MORNING_MARKET_BRIEF_DISABLED")
        return False
    if not MORNING_BRIEF_CHAT_ID:
        logger.warning("MORNING_MARKET_BRIEF_NOT_SCHEDULED | group chat ID missing")
        return False
    try:
        tz = ZoneInfo(MORNING_BRIEF_TIMEZONE)
    except Exception:
        logger.exception("MORNING_MARKET_BRIEF_NOT_SCHEDULED | invalid timezone")
        return False
    send_at = datetime_time(hour=MORNING_BRIEF_HOUR, minute=0, tzinfo=tz)
    job_queue.run_daily(
        morning_market_brief_job,
        time=send_at,
        days=tuple(range(7)),
        name="morning_market_brief",
    )
    logger.info(
        "MORNING_MARKET_BRIEF_SCHEDULED | hour=%s timezone=%s chat=%s",
        MORNING_BRIEF_HOUR, MORNING_BRIEF_TIMEZONE, MORNING_BRIEF_CHAT_ID,
    )
    return True


async def greeting_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip().lower()
    if update.effective_chat and update.effective_chat.type in {"group", "supergroup"}:
        return

    if text in {"hello", "hi", "gm", "hey", "salut", "buna", "bună"}:
        replies = [
            "👋 Welcome to WOODY!",
            "🪶 Glad to see you here!",
            "🚀 WOODY community growing!",
        ]
        await update.message.reply_text(random.choice(replies))


async def dashboard_status_job(_: ContextTypes.DEFAULT_TYPE) -> None:
    started = time.monotonic()
    try:
        await asyncio.to_thread(write_dashboard_status_json)
        logger.info("Public dashboard refresh completed in %.2fs", time.monotonic() - started)
    except Exception as e:
        logger.warning("Failed to update dashboard JSON after %.2fs: %s", time.monotonic() - started, e)


async def liquidity_rest_discovery_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    from core import liquidity_rest

    mode, started = context.job.data
    if mode not in {"shadow", "live"}:
        return
    start, end = liquidity_rest.bounds(int(time.time()), started)
    if start >= end:
        return

    def page(first, last, offset):
        return get_json(f"{MVX_API}/transfers", params={
            "token": WOODY, "after": first - 1, "before": last, "order": "asc",
            "from": offset, "size": liquidity_rest.PAGE,
            "fields": "timestamp,originalTxHash,txHash,function",
        })

    roots = await asyncio.to_thread(liquidity_rest.scan, page, start, end)
    if roots is None:
        logger.warning("WOODY LP REST discovery incomplete | mode=%s", mode)
        return
    candidates = liquidity_rest.missing(roots, ROOT_PENDING, ROOT_PROCESSED, ROOT_IN_PROGRESS)
    queued = 0
    if mode == "live" and int(time.time()) - (end + liquidity_rest.LAG) < liquidity_rest.INTERVAL:
        available = max(0, liquidity_rest.PENDING_LIMIT - len(ROOT_PENDING))
        for root in candidates[:min(available, liquidity_rest.MAX_ENQUEUE)]:
            add_root(root)
            queued += 1
    logger.info(
        "WOODY LP REST discovery | mode=%s lp_roots=%d missing=%d queued=%d",
        mode, len(roots), len(candidates), queued,
    )


async def trader_index_job(_: ContextTypes.DEFAULT_TYPE) -> None:
    from core import trader_board

    def page(start, end, offset):
        return get_json(f"{MVX_API}/transfers", params={
            "token": WOODY, "after": start - 1, "before": end, "order": "asc",
            "from": offset, "size": trader_board.PAGE, "fields": "timestamp,originalTxHash,txHash",
        })

    venues = set(WATCHED_POOLS) | {ROUTER_ADDRESS}
    await asyncio.to_thread(trader_board.sync, data_path("data/traders.sqlite3"), int(time.time()),
                            page, get_tx_details, lambda tx: trader_board.trader_delta(tx, WOODY, venues, is_real_wallet))


async def traders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from core import trader_board

    args = [arg.lower() for arg in (context.args or ["month"])]
    review = args[-1] == "review"
    if review:
        if (not update.effective_chat or update.effective_chat.type != "private"
                or not is_admin_user(update.effective_user.id if update.effective_user else None)):
            await update.effective_message.reply_text("Trader review is available only to the admin in private chat.")
            return
        args = args[:-1]
    if args not in (["month"], ["14d"], ["month", "previous"], ["14d", "previous"]):
        await update.effective_message.reply_text("Usage: /traders month|14d [previous]")
        return
    message = await asyncio.to_thread(trader_board.report, data_path("data/traders.sqlite3"),
                                      int(time.time()), args[0], len(args) == 2, review=review)
    await update.effective_message.reply_text(message)


async def lp_snapshot_job(_: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        result = await asyncio.to_thread(save_global_usd_snapshot)
        if result.get("ok") and not result.get("skipped"):
            snapshot = result.get("snapshot", {})
            logger.info("LP snapshot job saved %s holders=%s pools=%s/%s", snapshot.get("date"),
                        len(snapshot.get("holders", [])), len(reward_pool_coverage(snapshot.get("pools"))),
                        len(REWARD_LP_POOLS))
        elif not result.get("ok") and result.get("date"):
            logger.warning("LP snapshot blocked | date=%s reason=%s missing_pools=%s",
                           result.get("date"), result.get("reason"),
                           ", ".join(result.get("missing_pools", [])) or "none identified")
    except Exception as e:
        logger.warning("Failed to save LP snapshot: %s", e)

async def daily_lp_snapshot_job(_: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        result = await asyncio.to_thread(save_daily_lp_snapshot)
        if result.get("ok") and not result.get("skipped"):
            snapshot = result["snapshot"]
            logger.info("DAILY_LP_SNAPSHOT_SAVED | date=%s pools=%s/%s holders=%s",
                        result["date"], len(reward_pool_coverage(snapshot["pools"])),
                        len(REWARD_LP_POOLS), len(snapshot["holders"]))
        elif not result.get("ok"):
            logger.warning("DAILY_LP_SNAPSHOT_BLOCKED | date=%s reason=%s missing_pools=%s",
                           result.get("date"), result.get("reason"),
                           ", ".join(result.get("missing_pools", [])) or "none identified")
    except Exception:
        logger.exception("DAILY_LP_SNAPSHOT_ERROR")


def register_daily_lp_snapshots(queue) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    for minute, name in ((10, "woody_lp_daily_snapshot"), (45, "woody_lp_daily_snapshot_retry")):
        queue.run_daily(daily_lp_snapshot_job, time=datetime_time(hour=23, minute=minute, tzinfo=berlin),
                        name=name, job_kwargs={"coalesce": True, "max_instances": 1, "misfire_grace_time": 120})
    logger.info("DAILY_LP_SNAPSHOT_SCHEDULED | timezone=Europe/Berlin first=23:10 retry=23:45 pools=6")


async def christmas_lp_final_job(_: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        result = await asyncio.to_thread(save_christmas_lp_final)
        if result.get("ok") and not result.get("skipped"):
            snapshot = result["snapshot"]
            logger.info("CHRISTMAS_LP_FINAL_SAVED | scheduled=%s start=%s end=%s pools=6/6 holders=%s",
                        snapshot["scheduled_for_utc"], snapshot["capture_started_at_utc"],
                        snapshot["capture_completed_at_utc"], len(snapshot["holders"]))
        elif not result.get("ok"):
            logger.warning("CHRISTMAS_LP_FINAL_BLOCKED | reason=%s missing_pools=%s",
                           result.get("reason"),
                           ", ".join(result.get("missing_pools", [])) or "none identified")
    except Exception:
        logger.exception("CHRISTMAS_LP_FINAL_BLOCKED | unexpected capture error")


def register_christmas_lp_final(queue) -> None:
    if datetime.now(timezone.utc) >= LP_CHRISTMAS_CUTOFF:
        return
    queue.run_once(christmas_lp_final_job, when=LP_CHRISTMAS_CUTOFF,
                   name="woody_lp_christmas_2026_final",
                   job_kwargs={"max_instances": 1, "misfire_grace_time": LP_CHRISTMAS_START_GRACE})
    logger.info("CHRISTMAS_LP_FINAL_SCHEDULED | cutoff=%s pools=6", LP_CHRISTMAS_CUTOFF.isoformat())


def log_startup_settings() -> None:
    safe_settings = {
        "mvx_api": MVX_API,
        "ws_url": WS_URL,
        "woody_token_id": WOODY,
        "wegld_token_id": WEGLD,
        "enable_private_alerts": ENABLE_PRIVATE_ALERTS,
        "enable_group_alerts": ENABLE_GROUP_ALERTS,
        "use_webhooks": USE_WEBHOOKS,
        "webhook_path": WEBHOOK_PATH if USE_WEBHOOKS else "disabled",
        "webhook_port": WEBHOOK_PORT if USE_WEBHOOKS else "disabled",
        "api_timeout_seconds": API_TIMEOUT_SECONDS,
        "mvx_api_rate_limit_per_second": MVX_API_RATE_LIMIT_PER_SECOND,
        "mvx_api_rate_limit_burst": MVX_API_RATE_LIMIT_BURST,
        "check_holders_interval": CHECK_HOLDERS_INTERVAL,
        "public_status_host": PUBLIC_STATUS_HOST,
        "public_status_port": PUBLIC_STATUS_PORT,
        "public_status_interval": PUBLIC_STATUS_INTERVAL,
        "root_processing_concurrency": ROOT_PROCESSING_CONCURRENCY,
        "watched_pool_contracts": len(WATCHED_POOLS),
    }
    logger.info("Startup settings loaded | %s", json.dumps(safe_settings, sort_keys=True))
    active_lp_pools = [p for p in LP_POOLS if p.get("status") == "active"]
    subscribed_lp_ids = {_pool_label(p): p.get("lp_token") for p in active_lp_pools
                         if p.get("pair_address") in list(WATCHED_POOLS)[:9]}
    logger.info("LP reward pool coverage | configured=%s/%s ws_configured=%s/%s",
                len({label for p in active_lp_pools if (label := _pool_label(p)) in REWARD_LP_POOLS
                     and p.get("lp_token") == REWARD_LP_POOLS[label]}), len(REWARD_LP_POOLS),
                sum(subscribed_lp_ids.get(label) == token
                    for label, token in REWARD_LP_POOLS.items()), len(REWARD_LP_POOLS))



# =========================================================
# MAIN
# =========================================================
def main() -> None:
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN is missing")
    validate_runtime_config()
    log_startup_settings()
    load_runtime_state()

    async def post_init(application: Application) -> None:
        global WS_STOP_EVENT, WS_TASK, PUBLIC_HTTP_THREAD
        WS_STOP_EVENT = asyncio.Event()
        WS_TASK = application.create_task(ws_connect_loop(WS_STOP_EVENT))
        if PUBLIC_HTTP_THREAD is None or not PUBLIC_HTTP_THREAD.is_alive():
            PUBLIC_HTTP_THREAD = threading.Thread(target=start_public_status_server, daemon=True)
            PUBLIC_HTTP_THREAD.start()
        await asyncio.to_thread(write_dashboard_status_json)
        logger.info("Startup complete, websocket task launched")

    async def post_shutdown(_: Application) -> None:
        if WS_STOP_EVENT:
            WS_STOP_EVENT.set()
        if WS_TASK and not WS_TASK.done():
            WS_TASK.cancel()
            try:
                await WS_TASK
            except asyncio.CancelledError:
                pass

    app = Application.builder().token(TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_error_handler(telegram_error_handler)

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("monitor_health", monitor_health_command))
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("price", price_command))
    app.add_handler(CommandHandler("pret", price_command))
    app.add_handler(CommandHandler("liquidity", liquidity_command))
    app.add_handler(CommandHandler("holders", holders_command))
    app.add_handler(CommandHandler("snapshot", snapshot_command))
    app.add_handler(CommandHandler("pools", pools_command))
    app.add_handler(CommandHandler("lp_holders", lp_holders_command))
    app.add_handler(CommandHandler("traders", traders_command))
    app.add_handler(CommandHandler("lp_leaderboard", lp_leaderboard_command))
    app.add_handler(CommandHandler("lp_snapshots", lp_snapshots_command))
    app.add_handler(CommandHandler("lp_snapshot", lp_snapshot_command))
    app.add_handler(CommandHandler("lp_rewards", lp_rewards_command))
    app.add_handler(CommandHandler("lp_export", lp_export_command))
    app.add_handler(CommandHandler("chart", chart_command))
    app.add_handler(CommandHandler("buy", buy_command))
    app.add_handler(CommandHandler("summary", summary_command))
    app.add_handler(CommandHandler("analysis", analysis_command))
    app.add_handler(CommandHandler("pulse", pulse_command))
    app.add_handler(CommandHandler("risk", risk_command))
    app.add_handler(CommandHandler("wallets", wallets_command))
    app.add_handler(CommandHandler("accumulation", accumulation_command))
    app.add_handler(CommandHandler("fakepump", fakepump_command))
    app.add_handler(CommandHandler("diag", diagnostics_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, community_welcome_handler))
    app.add_handler(CommandHandler("testalert", testalert_command))
    from core.community_updates import register as register_community_updates
    register_community_updates(app)
    from core.liquidation_access import register as register_liquidation_access
    register_liquidation_access(app)
    from core.hatom_liquidations import register as register_hatom_liquidations
    register_hatom_liquidations(app)
    from core.xoxno_lending_watch import register as register_xoxno_lending_watch
    register_xoxno_lending_watch(app)
    app.add_handler(CallbackQueryHandler(menu_callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, greeting_handler))

    if app.job_queue is None:
        raise RuntimeError("JobQueue missing. Install python-telegram-bot[job-queue].")

    # A fresh process fences off earlier transactions, including its partial start second.
    liquidity_mode = os.getenv("WOODY_LP_REST_DISCOVERY", "off").strip().lower()
    if liquidity_mode in {"shadow", "live"}:
        from core import liquidity_rest
        app.job_queue.run_repeating(
            liquidity_rest_discovery_job, interval=liquidity_rest.INTERVAL,
            first=liquidity_rest.LAG + 15, name="woody_liquidity_rest_discovery",
            data=(liquidity_mode, int(time.time()) + 1),
            job_kwargs={"coalesce": True, "max_instances": 1},
        )
    elif liquidity_mode != "off":
        logger.warning("Unrecognized WOODY LP REST discovery setting; feature disabled")
    app.job_queue.run_repeating(trader_index_job, interval=60, first=40, name="woody_trader_index")
    register_morning_market_brief(app.job_queue)
    app.job_queue.run_repeating(check_holders, interval=CHECK_HOLDERS_INTERVAL, first=20)
    app.job_queue.run_repeating(process_pending_roots, interval=3, first=5)
    app.job_queue.run_repeating(
        dashboard_status_job, interval=PUBLIC_STATUS_INTERVAL, first=10,
        name="woody_dashboard_status", job_kwargs={"coalesce": True, "max_instances": 1},
    )
    app.job_queue.run_repeating(lp_snapshot_job, interval=LP_SNAPSHOT_CHECK_INTERVAL, first=30)
    # Extra month-end retry; normal hourly job also checks after 23:00 Berlin.
    # Already-saved checkpoints are skipped, so a second run cannot overwrite.
    app.job_queue.run_daily(
        lp_snapshot_job,
        time=datetime_time(hour=23, minute=45, tzinfo=ZoneInfo("Europe/Berlin")),
        name="lp_month_end_snapshot_last_chance",
    )
    register_daily_lp_snapshots(app.job_queue)
    register_christmas_lp_final(app.job_queue)
    if ENABLE_X_OFFICIAL_ALERTS:
        app.job_queue.run_repeating(x_official_posts_job, interval=X_POST_CHECK_INTERVAL, first=15)

    if USE_WEBHOOKS:
        webhook_url = f"{WEBHOOK_URL.rstrip('/')}{WEBHOOK_PATH}"
        logger.info(
            "WOODY Monitor V2 started in webhook mode | url=%s path=%s port=%s",
            webhook_url,
            WEBHOOK_PATH,
            WEBHOOK_PORT,
        )
        app.run_webhook(
            listen="0.0.0.0",
            port=WEBHOOK_PORT,
            url_path=WEBHOOK_PATH.lstrip("/"),
            webhook_url=webhook_url,
            drop_pending_updates=True,
        )
    else:
        logger.info("WOODY Monitor V2 started in polling mode...")
        app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
