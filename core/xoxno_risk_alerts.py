"""Private XOXNO MultiversX early warnings. No signing or transactions."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import requests
from telegram.error import TelegramError

from core.hatom_onchain import VmClient, address_decode
from core.liquidation_access import find_subscriber_by_username, recipient_ids
from core.xoxno_lending_watch import CONTROLLER

LOGGER = logging.getLogger(__name__)
FEED = "https://api.xoxno.com/lending/leaderboard"
ID = re.compile(r"XLEND-18dc6f-([0-9a-f]{1,16})")
ONE = 10**27
NEAR = 105 * 10**25
RESET = 108 * 10**25
MAX_TRACKED = 80
MAX_CHECKS = 36
MAX_NEW = 8
NFT_SAMPLE = 16
NFT_FEED = "https://api.multiversx.com/nfts"
MIN_RECHECK_SECONDS = 12
INTERVAL = 240


def enabled() -> bool:
    return os.getenv("ENABLE_XOXNO_PRIVATE_RISK_ALERTS", "").strip().lower() in {"1", "true", "on", "yes"}


def owner_id() -> int | None:
    raw = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
    return int(raw) if re.fullmatch(r"[1-9][0-9]{0,15}", raw) else None


def state_path() -> Path:
    return Path(os.getenv("DATA_DIR", "data")) / "xoxno_early_risk_state.json"


def load(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    if path.stat().st_size > 32_000:
        raise ValueError("Warning state too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("Invalid warning state")
    if len(doc) > MAX_TRACKED or any(not ID.fullmatch(key) or v not in {"near", "eligible"} for key, v in doc.items()):
        raise ValueError("Invalid warning state")
    return doc


def save(path: Path, state: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            name = handle.name
            json.dump(state, handle, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def discover(*, session=None) -> tuple[list[str], int]:
    """Bounded borrower leaderboard; a hint only, not a complete index."""
    session = session or requests.Session()
    selected: dict[str, Decimal] = {}
    pages = 0
    for page in range(6):
        try:
            r = session.get(FEED, params={"top":50, "skip":page * 50,
                        "orderBy":"borrowed", "orderDirection":"desc", "chain":"MVX"},
                        timeout=5, allow_redirects=False)
            r.raise_for_status()
            if len(r.content) > 400_000:
                raise ValueError("Oversized leaderboard page")
            rows = r.json()
            if not isinstance(rows, list) or len(rows) > 50:
                raise ValueError("Invalid leaderboard page")
        except (ValueError, requests.RequestException) as exc:
            LOGGER.info("XOXNO_PRIVATE_RISK_DISCOVERY_GAP | page=%s | error=%s", page+1, type(exc).__name__)
            break
        pages += 1
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = row.get("identifier")
            if not isinstance(key, str) or not ID.fullmatch(key):
                continue
            try:
                hf = Decimal(str(row["healthFactor"]))
                debt = Decimal(str(row["borrowed"]))
            except (ArithmeticError, KeyError, ValueError):
                continue
            if hf.is_finite() and debt.is_finite() and debt > 0 and Decimal("0.94") <= hf <= Decimal("1.15"):
                selected[key] = abs(hf - 1)
        if len(rows) < 50:
            break
    return sorted(selected, key=lambda key:(selected[key],key))[:MAX_NEW], pages


def sample_nfts(*, session=None, bucket: int | None = None) -> list[str]:
    """Rotate a small public position-NFT sample; chain views decide risk."""
    session = session or requests.Session()
    # Check recent emissions every cycle and rotate a second, older window.
    bucket = bucket if bucket is not None else int(time.time() // INTERVAL) % 12
    start = 8 + bucket * 8
    keys = []
    for offset in (0,start):
        try:
            r = session.get(NFT_FEED, params={"collection":"XLEND-18dc6f",
                "from":offset,"size":8,"fields":"identifier"},
                timeout=5,allow_redirects=False)
            r.raise_for_status()
            if len(r.content) > 160_000:
                raise ValueError("Oversized positions feed")
            rows = r.json()
            if not isinstance(rows,list) or len(rows) > 8:
                raise ValueError("Invalid positions feed")
            for row in rows:
                key = row.get("identifier") if isinstance(row,dict) else None
                if isinstance(key,str) and ID.fullmatch(key) and key not in keys:
                    keys.append(key)
        except (ValueError,requests.RequestException) as exc:
            LOGGER.info("XOXNO_PRIVATE_RISK_NFT_GAP | error=%s",type(exc).__name__)
    return keys

def health_factor(values: list[bytes]) -> int:
    if len(values) == 1:
        data = values[0]
        length = int.from_bytes(data[:4], "big")
        if length > 40 or len(data) != length + 8 or int.from_bytes(data[-4:], "big") != 27:
            raise ValueError("Unexpected health factor")
        return int.from_bytes(data[4:-4], "big")
    if len(values) == 2 and len(values[0]) <= 40 and values[1] == b"\x1b":
        return int.from_bytes(values[0], "big")
    raise ValueError("Unexpected health factor")


def read_position(key: str, *, vm=None) -> tuple[int, bool] | None:
    match = ID.fullmatch(key)
    if not match:
        return None
    try:
        vm = vm or VmClient(controller=CONTROLLER, timeout=4)
        number = int(match[1],16)
        raw = number.to_bytes(max(1,(number.bit_length()+7)//8),"big")
        start = time.monotonic()
        result = vm.query(CONTROLLER, "canBeLiquidated", [raw])
        if result not in ([b""], [b"\x00"], [b"\x01"]):
            return None
        eligible = result == [b"\x01"]
        hf = health_factor(vm.query(CONTROLLER, "getHealthFactor", [raw]))
        if time.monotonic() - start > MIN_RECHECK_SECONDS or (hf < ONE) != eligible:
            return None
        return hf, eligible
    except (ValueError, requests.RequestException):
        return None


def decision(old: str | None, reading: tuple[int, bool] | None) -> tuple[str | None,str | None]:
    if reading is None:
        return old, None
    hf, eligible = reading
    if (hf < ONE) != eligible:
        return old, None
    if hf >= RESET:
        return None, None
    if old == "near" and eligible:
        return "eligible", "eligible"
    if old is None and not eligible and hf <= NEAR:
        return "near", "near"
    return old, None


def collect(tracked: dict[str,str]):
    found, pages = discover()
    # Reserve room for new warnings and rotate tracked IDs if the list grows.
    keys = sorted(tracked)
    limit = MAX_CHECKS - MAX_NEW - NFT_SAMPLE
    offset = int(time.time() // INTERVAL) * limit % max(1,len(keys))
    keys = (keys[offset:] + keys[:offset])[:limit]
    keys += [key for key in found if key not in tracked]
    keys += [key for key in sample_nfts() if key not in tracked and key not in keys]
    with ThreadPoolExecutor(max_workers=4) as worker:
        readings = dict(zip(keys, worker.map(read_position, keys)))
    return readings, pages


def current_wallet(key: str) -> str | None:
    """Resolve the current NFT holder from MultiversX, never a historical owner."""
    if not ID.fullmatch(key):
        return None
    try:
        r = requests.get(f"{NFT_FEED}/{key}/accounts", params={"size": 2},
                         timeout=4, allow_redirects=False)
        if r.status_code != 200 or len(r.content) > 8_192:
            return None
        rows = r.json()
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return None
        if rows[0].get("balance") != "1":
            return None
        wallet = rows[0].get("address")
        address_decode(wallet)
        return wallet
    except (ValueError, requests.RequestException):
        return None


def caption(updates: list[tuple[str,str,int]], wallets: dict[str, str | None]) -> str:
    lines = ["XOXNO · Alerte private de lichidare"]
    for key, event, hf in updates:
        state = "Eligibilă acum" if event == "eligible" else "Aproape de prag, încă neeligibilă"
        lines.append(f"• Poziție {key}: {state} (factor {Decimal(hf)/Decimal(ONE):.3f})")
        wallet = wallets.get(key)
        if wallet:
            lines.extend((f"  Portofel deținător: {wallet}", f"  https://explorer.multiversx.com/accounts/{wallet}"))
        else:
            lines.append("  Portofel deținător: indisponibil la verificare")
    lines.append("Prag de lichidare: factor sub 1. Nu indică profit și nu execută tranzacții.")
    return "\n".join(lines)


def invited_recipient(owner: int) -> int | None:
    raw = os.getenv("XOXNO_PRIVATE_RISK_SECOND_TELEGRAM_ID", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,15}", raw):
        return None
    target = int(raw)
    return target if target != owner and target in recipient_ids() else None


async def resolve_second_chat(bot, owner: int) -> int | None:
    if os.getenv("XOXNO_PRIVATE_RISK_SECOND_TELEGRAM_ID", "").strip():
        return invited_recipient(owner)
    handle = os.getenv("XOXNO_PRIVATE_RISK_SECOND_USERNAME", "").strip().removeprefix("@").casefold()
    if not re.fullmatch(r"[a-z0-9_]{5,32}", handle):
        return None
    candidate = find_subscriber_by_username(handle)
    if not candidate or candidate == owner or candidate not in recipient_ids():
        LOGGER.info("XOXNO_PRIVATE_RISK_SECOND_PENDING | reason=not_uniquely_enrolled")
        return None
    pin = state_path().with_name(f"xoxno_early_risk_pin_{handle}.json")
    try:
        try:
            if pin.stat().st_size > 512:
                raise ValueError("Invalid recipient pin")
            pinned = json.loads(pin.read_text(encoding="utf-8"))
            if pinned != {"id": str(candidate)}:
                LOGGER.warning("XOXNO_PRIVATE_RISK_SECOND_PENDING | reason=binding_mismatch")
                return None
        except FileNotFoundError:
            pinned = None
        chat = await bot.get_chat(candidate, connect_timeout=5, read_timeout=5, pool_timeout=5)
        if chat.id != candidate or chat.type != "private" or (chat.username or "").casefold() != handle:
            LOGGER.warning("XOXNO_PRIVATE_RISK_SECOND_PENDING | reason=identity_mismatch")
            return None
        if pinned is None:
            save(pin, {"id": str(candidate)})
        return candidate
    except (OSError, ValueError, TelegramError) as exc:
        LOGGER.warning("XOXNO_PRIVATE_RISK_SECOND_PENDING | reason=%s", type(exc).__name__)
        return None


async def deliver(context, chat_id, path, old, readings, wallets, *, second=False) -> int:
    state = dict(old)
    new = []
    for key, reading in readings.items():
        value, event = decision(old.get(key), reading)
        if value is None:
            state.pop(key, None)
        elif event is None:
            state[key] = value
        elif reading:
            new.append((key, event, reading[0]))
    new.sort(key=lambda row: (row[1] != "eligible", row[2]))
    batch = []
    for key, event, hf in new:
        if len(batch) == 5:
            break
        if key in state or len(state) < MAX_TRACKED:
            state[key] = event
            batch.append((key, event, hf))
    if batch:
        missing = [key for key, _, _ in batch if key not in wallets]
        found = await asyncio.gather(*(asyncio.to_thread(current_wallet, key) for key in missing))
        wallets.update(zip(missing, found))
        if second and chat_id not in recipient_ids():
            return 0
        msg = await context.bot.send_message(chat_id=chat_id, text=caption(batch, wallets),
                                             disable_web_page_preview=True)
        if not msg or not getattr(msg, "message_id", None):
            raise ValueError("Telegram did not confirm delivery")
    save(path, state)
    return len(batch)


async def run(context) -> None:
    owner = owner_id()
    if not enabled() or not owner:
        return
    path = state_path()
    secondary = await resolve_second_chat(context.bot, owner)
    candidates = [(owner, path, "owner")]
    if secondary:
        candidates.append((secondary, path.with_name(f"xoxno_early_risk_subscriber_{secondary}.json"), "second"))
    ready = []
    tracked = {}
    for chat_id, file, kind in candidates:
        try:
            old = load(file)
            save(file, old)
            tracked.update(old)
            ready.append((chat_id, file, kind, old))
        except (OSError, ValueError) as exc:
            LOGGER.warning("XOXNO_PRIVATE_RISK_STATE_UNAVAILABLE | recipient=%s | error=%s", kind, type(exc).__name__)
    if not ready:
        return
    try:
        readings, pages = await asyncio.to_thread(collect, tracked)
    except (OSError, ValueError, requests.RequestException) as exc:
        LOGGER.warning("XOXNO_PRIVATE_RISK_SCAN_SKIPPED | error=%s", type(exc).__name__)
        return
    sent = {"owner": 0, "second": 0}
    wallets: dict[str, str | None] = {}
    for chat_id, file, kind, old in ready:
        if kind == "second" and chat_id not in recipient_ids():
            continue
        try:
            sent[kind] = await deliver(context, chat_id, file, old, readings, wallets, second=(kind == "second"))
        except Exception as exc:
            LOGGER.warning("XOXNO_PRIVATE_RISK_DELIVERY_UNCONFIRMED | recipient=%s | error=%s", kind, type(exc).__name__)
    LOGGER.info("XOXNO_PRIVATE_RISK_SCAN | pages=%s | checked=%s | verified=%s | sent=%s | second_sent=%s",
                pages, len(readings), sum(v is not None for v in readings.values()), sent["owner"], sent["second"])


def register(app) -> None:
    if enabled() and owner_id() and app.job_queue:
        app.job_queue.run_repeating(
            run, interval=INTERVAL, first=110,
            name="xoxno_private_early_liquidation_risk",
            job_kwargs={"max_instances": 1, "coalesce": True},
        )
        LOGGER.info("XOXNO_PRIVATE_RISK_WATCH_SCHEDULED | interval=%s",INTERVAL)
