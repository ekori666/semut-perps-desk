"""Live crypto perps trading bot for predicted-perps-week-01 (Python 3, stdlib only).

Conservative momentum bot. Reads secrets by path via env; never commits keys.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ASSET_CLASS = "crypto"
TIME_IN_FORCE = "gtc"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
UNIT_MULTIPLIER = 1.0
DEADLINE = "2027-01-02T23:48:00Z"

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
TAG_RE = re.compile(r"^mf1\.[0-9a-fA-F]{8}\.\d+$")
RACE_TAG_RE = re.compile(r"^mf1\.([0-9a-fA-F]{8})\.(\d+)$")

DEFAULT_SYMBOLS = "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID"
BINANCE_SYMBOLS = {
    "BTC-PERP.HYPERLIQUID": "BTCUSDT",
    "ETH-PERP.HYPERLIQUID": "ETHUSDT",
    "SOL-PERP.HYPERLIQUID": "SOLUSDT",
    "XRP-PERP.HYPERLIQUID": "XRPUSDT",
    "HYPE-PERP.HYPERLIQUID": "HYPEUSDT",
    "NEAR-PERP.HYPERLIQUID": "NEARUSDT",
    "ZEC-PERP.HYPERLIQUID": "ZECUSDT",
    "ADA-PERP.HYPERLIQUID": "ADAUSDT",
    "DOGE-PERP.HYPERLIQUID": "DOGEUSDT",
    "LINK-PERP.HYPERLIQUID": "LINKUSDT",
    "AVAX-PERP.HYPERLIQUID": "AVAXUSDT",
}

# ---------------------------------------------------------------------------
# Environment helpers
# ---------------------------------------------------------------------------

def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()

def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default

def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default

def env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip() == "1"

def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")

# ---------------------------------------------------------------------------
# HTTP helpers (retries + browser-like UA)
# ---------------------------------------------------------------------------

def _sleep_backoff(attempt: int) -> None:
    time.sleep(min(30.0, 2 ** attempt))

def http_call(url: str, method: str = "GET", data: bytes | None = None,
              headers: dict[str, str] | None = None, transport: Callable | None = None,
              timeout: int = 30) -> tuple[int, bytes]:
    headers = dict(headers or {})
    headers.setdefault("User-Agent", USER_AGENT)
    headers.setdefault("Accept", "application/json")
    if transport is not None:
        status, body = transport(url, method, data, headers)
        if isinstance(body, str):
            body = body.encode("utf-8")
        return int(status), body if body is not None else b""
    last_exc: Exception | None = None
    for attempt in range(6):
        try:
            req = Request(url, data=data, method=method, headers=headers)
            with urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except HTTPError as exc:
            body = exc.read()
            # Retry on rate limit / server errors; raise on other 4xx.
            if exc.code in (429, 500, 502, 503, 504) and attempt < 5:
                _sleep_backoff(attempt)
                last_exc = exc
                continue
            raise RuntimeError(f"HTTP {exc.code} {url}: {body.decode('utf-8', errors='replace')[:400]}") from exc
        except (URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_exc = exc
            if attempt < 5:
                _sleep_backoff(attempt)
                continue
            raise RuntimeError(f"request failed {url}: {exc}") from exc
    raise RuntimeError(f"request failed {url}: {last_exc}")

def api_json(base_url: str, api_key: str, path: str, payload: Any = None,
             method: str | None = None, transport: Callable | None = None) -> Any:
    url = f"{base_url.rstrip('/')}{path}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    if method is None:
        method = "POST" if payload is not None else "GET"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    status, body = http_call(url, method, data, headers, transport=transport)
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status} {path}: {body.decode('utf-8', errors='replace')[:400]}")
    if not body:
        return {}
    return json.loads(body.decode("utf-8"))

def fetch_json(url: str, payload: Any = None, transport: Callable | None = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    status, body = http_call(url, "POST" if payload is not None else "GET", data, headers, transport=transport)
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status} {url}: {body.decode('utf-8', errors='replace')[:400]}")
    return json.loads(body.decode("utf-8"))

# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def utc_now() -> float:
    return time.time()

def utc_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()

def end_of_utc_day(ts: float) -> float:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    # next midnight
    from datetime import timedelta
    return (midnight + timedelta(days=1)).timestamp()

def parse_iso(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()

DEADLINE_TS = parse_iso(DEADLINE)

def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out

def compute_signal(closes: list[float]) -> float:
    """Return signed score in [-1, 1]. 0.0 when flat/insufficient."""
    if len(closes) < 12:
        return 0.0
    fast = ema(closes[-12:], 12) if False else ema(closes, 12)
    # Use EMA over full series but recent emphasis already in EMA.
    slow = ema(closes, 36) if len(closes) >= 36 else ema(closes, len(closes))
    if slow <= 0:
        return 0.0
    trend = (fast / slow - 1.0) * 50.0
    # 4h momentum (16 bars of 15m)
    if len(closes) >= 17:
        mom4 = (closes[-1] / closes[-17] - 1.0) * 5.0
    else:
        mom4 = 0.0
    if len(closes) >= 49:
        mom12 = (closes[-1] / closes[-49] - 1.0) * 3.0
    else:
        mom12 = 0.0
    raw = 0.45 * trend + 0.35 * mom4 + 0.20 * mom12
    return math.tanh(raw)

def aggregate_strength(scores: dict[str, float]) -> float:
    vals = [abs(v) for v in scores.values() if abs(v) >= 0.15]
    if not vals:
        return 0.0
    return min(1.0, sum(vals) / len(vals))

def compute_targets(equity: float, prices: dict[str, float], scores: dict[str, float],
                   allow_short: bool = True, max_gross_frac: float = 0.40,
                   per_symbol_cap: float = 0.18) -> tuple[dict[str, float], float]:
    targets = {s: 0.0 for s in scores}
    selected = {}
    for sym, sc in scores.items():
        if sym not in prices:
            continue
        if abs(sc) < 0.15:
            continue
        if sc < 0 and not allow_short:
            continue
        selected[sym] = sc
    if not selected:
        return targets, 0.0
    agg = aggregate_strength(selected)
    gross = max_gross_frac * equity * agg
    total_abs = sum(abs(v) for v in selected.values())
    for sym, sc in selected.items():
        share = abs(sc) / total_abs
        desired = gross * share
        cap = per_symbol_cap * equity
        if desired > cap:
            desired = cap
        targets[sym] = math.copysign(desired, sc)
    return targets, agg

def min_trade_delta(equity: float, fee_bps: float = 0.0) -> float:
    base = max(2500.0, 0.025 * equity)
    if fee_bps > 25.0:
        base *= 2.0
    return base

def round_to_increment(value: float, increment: str | float | None) -> float:
    try:
        inc = float(increment) if increment is not None else 0.0
    except (TypeError, ValueError):
        inc = 0.0
    if inc <= 0:
        return value
    return round(value / inc) * inc

def clip_cap_for(symbol: str, clip_caps: dict[str, float]) -> float:
    return float(clip_caps.get(symbol, 5000.0))

@dataclass
class PositionInfo:
    qty: float = 0.0
    qty_text: str = "0"

# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------

@dataclass
class PersistedState:
    order_counter: int = 0
    bot_start_ts: float = 0.0
    day_start_date: str = ""
    day_start_equity: float = 0.0
    day_peak_equity: float = 0.0
    all_time_peak: float = 0.0
    stand_down_until: float = 0.0
    stand_down_reason: str = ""
    fills_estimate: int = 0
    accepted_orders: int = 0
    last_rebalance_ts: float = 0.0
    clip_caps: dict[str, float] = field(default_factory=dict)
    assurance_last_ts: float = 0.0
    assurance_pending_sell: bool = False
    fee_bps: float = 0.0
    rebalance_interval: int = 900

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_counter": self.order_counter,
            "bot_start_ts": self.bot_start_ts,
            "day_start_date": self.day_start_date,
            "day_start_equity": self.day_start_equity,
            "day_peak_equity": self.day_peak_equity,
            "all_time_peak": self.all_time_peak,
            "stand_down_until": self.stand_down_until,
            "stand_down_reason": self.stand_down_reason,
            "fills_estimate": self.fills_estimate,
            "accepted_orders": self.accepted_orders,
            "last_rebalance_ts": self.last_rebalance_ts,
            "clip_caps": self.clip_caps,
            "assurance_last_ts": self.assurance_last_ts,
            "assurance_pending_sell": self.assurance_pending_sell,
            "fee_bps": self.fee_bps,
            "rebalance_interval": self.rebalance_interval,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PersistedState":
        s = cls()
        for k, v in d.items():
            if hasattr(s, k):
                setattr(s, k, v)
        return s

def state_path() -> Path:
    return Path(env_str("STATE_PATH", "/data/home/makefun/predicted-perps/state.json"))

def heartbeat_path() -> Path:
    return Path(env_str("HEARTBEAT_PATH", "/data/home/makefun/predicted-perps/heartbeat.json"))

def log_path() -> Path:
    return Path(env_str("LOG_PATH", "/data/home/makefun/predicted-perps/bot.log"))

def jsonl_path() -> Path:
    return Path(env_str("JSONL_PATH", "/data/home/makefun/predicted-perps/bot.jsonl"))

def load_state() -> PersistedState:
    p = state_path()
    if not p.exists():
        return PersistedState()
    try:
        return PersistedState.from_dict(json.loads(p.read_text(encoding="utf-8")))
    except Exception:
        return PersistedState()

def save_state(s: PersistedState) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(s.to_dict(), indent=2), encoding="utf-8")
    tmp.replace(p)

def log_line(msg: str) -> None:
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now(timezone.utc).isoformat()} {msg}\n")

def log_json(obj: dict[str, Any]) -> None:
    p = jsonl_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj) + "\n")

def write_heartbeat(data: dict[str, Any]) -> None:
    p = heartbeat_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(p)

# ---------------------------------------------------------------------------
# Venue helpers
# ---------------------------------------------------------------------------

def fetch_account(base_url: str, api_key: str, transport: Callable | None = None) -> dict[str, Any]:
    return api_json(base_url, api_key, "/v1/account", transport=transport)

def fetch_positions(base_url: str, api_key: str, transport: Callable | None = None) -> dict[str, PositionInfo]:
    raw = api_json(base_url, api_key, "/v1/positions", transport=transport)
    out: dict[str, PositionInfo] = {}
    for item in (raw.get("items") or []):
        sym = str(item.get("symbol"))
        out[sym] = PositionInfo(qty=float(item.get("qty") or 0.0), qty_text=str(item.get("qty") or "0"))
    return out

def fetch_public_prices(symbols: list[str], transport: Callable | None = None) -> dict[str, float]:
    mids = fetch_json("https://api.hyperliquid.xyz/info", payload={"type": "allMids"}, transport=transport)
    prices: dict[str, float] = {}
    for symbol in symbols:
        if "-PERP." not in symbol:
            continue
        coin, _, venue = symbol.partition("-PERP.")
        if venue != "HYPERLIQUID":
            continue
        if coin not in mids:
            continue
        try:
            mid = float(mids[coin])
        except (TypeError, ValueError):
            continue
        if math.isfinite(mid) and mid > 0:
            prices[symbol] = mid
    return prices

def own_price(price_feed_url: str, reference_prices: dict[str, float], reference_price: float | None, symbol: str) -> float | None:
    if price_feed_url:
        try:
            doc = fetch_json(price_feed_url.replace("{symbol}", quote(symbol, safe="")))
            for key in (symbol, "mid", "last", "price", "bid"):
                raw_val = doc.get(key) if isinstance(doc, dict) else None
                if raw_val is not None:
                    price = float(raw_val)
                    if math.isfinite(price) and price > 0:
                        return price
        except Exception:
            pass
    if symbol in reference_prices:
        return reference_prices[symbol]
    return reference_price

def fetch_klines(symbol: str) -> list[float]:
    bsym = BINANCE_SYMBOLS.get(symbol)
    if not bsym:
        base = symbol.split("-PERP.")[0]
        bsym = base + "USDT"
    url = f"https://api.binance.com/api/v3/klines?symbol={bsym}&interval=15m&limit=120"
    data = fetch_json(url)
    closes = []
    for row in data:
        try:
            closes.append(float(row[4]))
        except (TypeError, ValueError, IndexError):
            continue
    return closes

def fetch_instrument_map(base_url: str, api_key: str, symbols: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        try:
            out[sym] = api_json(base_url, api_key, f"/v1/instruments/{quote(sym, safe='')}")
        except Exception:
            out[sym] = {}
    return out

def reconcile_order_counter(state: PersistedState, base_url: str, api_key: str) -> None:
    max_n = state.order_counter
    cursor = None
    for _ in range(20):
        q = "/v1/orders?limit=200"
        if cursor:
            q += f"&cursor={quote(str(cursor), safe='')}"
        try:
            page = api_json(base_url, api_key, q)
        except Exception:
            break
        for item in (page.get("items") or []):
            cid = str(item.get("client_order_id") or "")
            m = RACE_TAG_RE.match(cid)
            if m:
                try:
                    max_n = max(max_n, int(m.group(2)))
                except ValueError:
                    pass
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    state.order_counter = max_n

def fetch_fills_count(base_url: str, api_key: str) -> int:
    count = 0
    cursor = None
    for _ in range(20):
        q = "/v1/fills?limit=200"
        if cursor:
            q += f"&cursor={quote(str(cursor), safe='')}"
        try:
            page = api_json(base_url, api_key, q)
        except Exception:
            break
        count += len(page.get("items") or [])
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    return count

def effective_fee_bps(base_url: str, api_key: str) -> float:
    # Best-effort: use recent fills fees/notional.
    try:
        page = api_json(base_url, api_key, "/v1/fills?limit=200")
    except Exception:
        return 0.0
    total_fee = 0.0
    total_notional = 0.0
    for item in (page.get("items") or []):
        try:
            fee = float(item.get("fees") or 0.0)
        except (TypeError, ValueError):
            fee = 0.0
        # notional may be on fill
        notional = 0.0
        for key in ("notional", "fill_notional", "qty"):
            if key in item:
                try:
                    v = float(item.get(key) or 0.0)
                except (TypeError, ValueError):
                    v = 0.0
                if key == "qty":
                    price = float(item.get("price") or item.get("avg_price") or 0.0)
                    notional = v * price
                else:
                    notional = v
                break
        total_fee += fee
        total_notional += abs(notional)
    if total_notional <= 0:
        return 0.0
    return (total_fee / total_notional) * 10000.0

# ---------------------------------------------------------------------------
# Order placement
# ---------------------------------------------------------------------------

def post_order(base_url: str, api_key: str, order: dict[str, Any], transport: Callable | None = None) -> dict[str, Any]:
    return api_json(base_url, api_key, "/v1/orders", payload=order, transport=transport)

def cancel_open_tagged_orders(base_url: str, api_key: str, commit8: str,
                             transport: Callable | None = None) -> int:
    """Cancel open orders tagged mf1.<commit8>.* (never the mf1: bind order)."""
    cancelled = 0
    cursor = None
    tag_prefix = f"mf1.{commit8.lower()}."
    for _ in range(20):
        q = "/v1/orders?status=open&limit=200"
        if cursor:
            q += f"&cursor={quote(str(cursor), safe='')}"
        try:
            page = api_json(base_url, api_key, q, transport=transport)
        except Exception:
            break
        for item in (page.get("items") or []):
            cid = str(item.get("client_order_id") or "")
            oid = str(item.get("id") or "")
            if not oid or not cid.lower().startswith(tag_prefix):
                continue
            try:
                api_json(base_url, api_key, f"/v1/orders/{quote(oid, safe='')}",
                         method="DELETE", transport=transport)
                cancelled += 1
            except Exception:
                pass
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    return cancelled


def place_tagged_order(base_url: str, api_key: str, commit8: str, counter: int,
                      symbol: str, side: str, order_type: str, price: float,
                      notional: float | None = None, qty: str | None = None,
                      limit_price: float | None = None, instrument: dict[str, Any] | None = None,
                      transport: Callable | None = None, dry_run: bool = False) -> tuple[bool, int, dict[str, Any] | None, str | None]:
    instrument = instrument or {}
    client_order_id = f"mf1.{commit8}.{counter}"
    if notional is not None:
        notional = max(0.0, float(notional))
    if dry_run:
        print(f"DRY-RUN {side} {symbol} notional={notional} qty={qty} limit={limit_price} id={client_order_id}")
        return True, counter, {"dry_run": True}, None
    order: dict[str, Any] = {
        "client_order_id": client_order_id,
        "symbol": symbol,
        "asset_class": ASSET_CLASS,
        "side": side,
        "type": order_type,
        "time_in_force": TIME_IN_FORCE,
    }
    if notional is not None and qty is None:
        order["notional"] = f"{notional:.2f}"
    if qty is not None:
        order["qty"] = str(qty)
    if limit_price is not None:
        inc = instrument.get("price_increment")
        lp = round_to_increment(limit_price, inc)
        order["limit_price"] = f"{lp:.6f}".rstrip("0").rstrip(".")
        if "." not in order["limit_price"]:
            order["limit_price"] += ".0" if False else order["limit_price"]
    if order.get("limit_price") in (None, ""):
        order.pop("limit_price", None)
    try:
        accepted = post_order(base_url, api_key, order, transport=transport)
        return True, counter, accepted, None
    except Exception as exc:
        msg = str(exc)
        log_line(f"{symbol} order refused: {msg}")
        return False, counter, None, msg

# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

def stand_down_active(state: PersistedState, now: float) -> bool:
    return bool(state.stand_down_until and now < state.stand_down_until)

def update_day_state(state: PersistedState, equity: float, now: float) -> None:
    d = utc_date(now)
    if state.day_start_date != d:
        state.day_start_date = d
        state.day_start_equity = equity
        state.day_peak_equity = equity
        if state.stand_down_reason in ("daily_loss", "profit_lock"):
            state.stand_down_until = 0.0
            state.stand_down_reason = ""
    state.day_peak_equity = max(state.day_peak_equity or equity, equity)
    state.all_time_peak = max(state.all_time_peak or equity, equity)
    if state.bot_start_ts <= 0:
        state.bot_start_ts = now

def day_pnl_pct(state: PersistedState, equity: float) -> float:
    if state.day_start_equity <= 0:
        return 0.0
    return (equity - state.day_start_equity) / state.day_start_equity

def check_guards(state: PersistedState, equity: float, now: float) -> tuple[bool, bool]:
    """Return (should_flatten, entries_allowed). Mutates stand_down."""
    should_flatten = False
    entries_allowed = True
    if now >= DEADLINE_TS:
        should_flatten = True
        state.stand_down_until = max(state.stand_down_until, DEADLINE_TS + 86400)
        state.stand_down_reason = "deadline"
        entries_allowed = False
        return should_flatten, entries_allowed
    # 45 min before deadline: flatten + stand down
    if now >= DEADLINE_TS - 45 * 60:
        should_flatten = True
        state.stand_down_until = max(state.stand_down_until, DEADLINE_TS + 86400)
        state.stand_down_reason = "deadline_flatten"
        entries_allowed = False
    # final 2 hours: no new entries
    if now >= DEADLINE_TS - 2 * 3600:
        entries_allowed = False
    # daily loss guard
    if state.day_start_equity > 0 and equity < state.day_start_equity * 0.99:
        should_flatten = True
        state.stand_down_until = max(state.stand_down_until, end_of_utc_day(now))
        state.stand_down_reason = "daily_loss"
        entries_allowed = False
    # profit lock
    if state.day_start_equity > 0 and equity >= state.day_start_equity * 1.015:
        state.day_peak_equity = max(state.day_peak_equity, equity)
        if equity <= state.day_peak_equity * (1 - 0.004):
            should_flatten = True
            state.stand_down_until = max(state.stand_down_until, end_of_utc_day(now))
            state.stand_down_reason = "profit_lock"
            entries_allowed = False
    # drawdown from all-time peak
    if state.all_time_peak > 0 and equity < state.all_time_peak * (1 - 0.025):
        should_flatten = True
        state.stand_down_until = max(state.stand_down_until, now + 12 * 3600)
        state.stand_down_reason = "drawdown"
        entries_allowed = False
    if stand_down_active(state, now):
        entries_allowed = False
    return should_flatten, entries_allowed

def fill_assurance_allowed(state: PersistedState, fills: int, equity: float, now: float) -> bool:
    if fills >= 12:
        return False
    if state.bot_start_ts <= 0 or (now - state.bot_start_ts) < 12 * 3600:
        return False
    if stand_down_active(state, now):
        return False
    if day_pnl_pct(state, equity) < -0.003:
        return False
    if state.assurance_last_ts > 0 and (now - state.assurance_last_ts) < 45 * 60:
        return False
    return True

# ---------------------------------------------------------------------------
# Main cycle
# ---------------------------------------------------------------------------

def run_cycle(state: PersistedState, config: dict[str, Any]) -> None:
    base_url = config["base_url"]
    api_key = config["api_key"]
    transport = config.get("transport")
    symbols = config["symbols"]
    commit8 = config["commit8"]
    allow_short = config.get("allow_short", True)
    dry_run = config.get("dry_run", False)
    now = utc_now()

    account = fetch_account(base_url, api_key, transport=transport)
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError("Account equity unavailable or non-positive")
    cash = float(account.get("cash") or 0.0)
    buying_power = float(account.get("buying_power") or 0.0)

    positions = fetch_positions(base_url, api_key, transport=transport)

    update_day_state(state, equity, now)
    should_flatten, entries_allowed = check_guards(state, equity, now)

    # prices
    public_prices: dict[str, float] = {}
    try:
        public_prices = fetch_public_prices(symbols, transport=transport)
    except Exception as exc:
        log_line(f"price source failed: {exc}")

    price_map: dict[str, float] = {}
    for sym in symbols:
        p = public_prices.get(sym)
        if p is None:
            p = own_price(config.get("price_feed_url", ""), config.get("reference_prices", {}),
                          config.get("reference_price"), sym)
        if p:
            price_map[sym] = float(p)

    # signals
    scores: dict[str, float] = {}
    for sym in symbols:
        try:
            closes = fetch_klines(sym)
            scores[sym] = compute_signal(closes)
        except Exception as exc:
            log_line(f"{sym} signal fetch failed: {exc}")
            scores[sym] = 0.0

    # instrument map
    inst_map = config.get("instrument_map") or fetch_instrument_map(base_url, api_key, symbols)
    config["instrument_map"] = inst_map

    # fills + fees
    fills = fetch_fills_count(base_url, api_key)
    state.fills_estimate = max(state.fills_estimate, fills)
    fee_bps = effective_fee_bps(base_url, api_key)
    if fee_bps > 0:
        state.fee_bps = fee_bps
    if state.fee_bps > 25.0:
        state.min_trade_delta_multiplier = 2.0  # stored implicitly via function usage
    # rebalance interval adjust
    if state.fee_bps > 25.0:
        state.rebalance_interval = 1800
    else:
        state.rebalance_interval = 900

    min_delta = min_trade_delta(equity, state.fee_bps)

    # flatten if required
    last_action = "hold"
    if should_flatten or stand_down_active(state, now):
        cancel_open_tagged_orders(base_url, api_key, commit8, transport=transport)
        # place closing orders
        for sym, pos in positions.items():
            if pos.qty == 0:
                continue
            price = price_map.get(sym)
            if not price:
                continue
            side = "sell" if pos.qty > 0 else "buy"
            notional = abs(pos.qty) * price
            cap = clip_cap_for(sym, state.clip_caps)
            clip = min(notional, cap)
            if clip < 1.0:
                continue
            state.order_counter += 1
            ok, _, _, err = place_tagged_order(
                base_url, api_key, commit8, state.order_counter,
                sym, side, "market", price, notional=clip, instrument=inst_map.get(sym, {}),
                transport=transport, dry_run=dry_run)
            if ok and err is None:
                pass
            if (not ok) and err and "volume_cap" in err:
                state.clip_caps[sym] = max(100.0, clip_cap_for(sym, state.clip_caps) / 2.0)
            if ok and not dry_run:
                state.accepted_orders += 1
            last_action = "flatten"
        # ensure stand down
        if should_flatten:
            last_action = "flatten"

    # fill assurance
    assurance_acted = False
    if (not should_flatten and not stand_down_active(state, now)
            and fill_assurance_allowed(state, state.fills_estimate, equity, now)):
        # most liquid perp
        target_sym = "BTC-PERP.HYPERLIQUID" if "BTC-PERP.HYPERLIQUID" in symbols else symbols[0]
        price = price_map.get(target_sym)
        if price and target_sym in price_map:
            clip = 1750.0
            if state.assurance_pending_sell:
                side = "sell"
                state.assurance_pending_sell = False
            else:
                side = "buy"
                state.assurance_pending_sell = True
            state.order_counter += 1
            ok, _, _, err = place_tagged_order(
                base_url, api_key, commit8, state.order_counter,
                target_sym, side, "limit", price, notional=clip,
                limit_price=price * (1.0003 if side == "buy" else 0.9997),
                instrument=inst_map.get(target_sym, {}), transport=transport, dry_run=dry_run)
            if (not ok) and err and "volume_cap" in err:
                state.clip_caps[target_sym] = max(100.0, clip_cap_for(target_sym, state.clip_caps) / 2.0)
            if ok and not dry_run:
                state.accepted_orders += 1
            state.assurance_last_ts = now
            assurance_acted = True
            last_action = "assurance_" + side

    # rebalance
    rebalance_due = (now - state.last_rebalance_ts) >= state.rebalance_interval
    if (not should_flatten and not stand_down_active(state, now) and entries_allowed
            and rebalance_due and not assurance_acted):
        cancel_open_tagged_orders(base_url, api_key, commit8, transport=transport)
        targets, agg = compute_targets(equity, price_map, scores, allow_short=allow_short)
        # if final 2h no new entries: zero positive new targets? targets all zero already entries_allowed false; but compute targets would open. Guard:
        if not entries_allowed:
            targets = {s: 0.0 for s in targets}
        for sym in symbols:
            price = price_map.get(sym)
            if not price:
                continue
            pos = positions.get(sym, PositionInfo())
            current_notional = pos.qty * price
            target = targets.get(sym, 0.0)
            delta = target - current_notional
            if abs(delta) < min_delta:
                continue
            # clip
            cap = clip_cap_for(sym, state.clip_caps)
            clip = min(abs(delta), cap)
            # min order notional
            min_notional = float(inst_map.get(sym, {}).get("min_qty") or 0.00001) * price * 1.1
            if clip < min_notional:
                continue
            side = "buy" if delta > 0 else "sell"
            # if reducing/closing, still notional okay
            state.order_counter += 1
            ok, _, accepted, err = place_tagged_order(
                base_url, api_key, commit8, state.order_counter,
                sym, side, "limit", price, notional=clip,
                limit_price=price * (1.0003 if side == "buy" else 0.9997),
                instrument=inst_map.get(sym, {}), transport=transport, dry_run=dry_run)
            if (not ok) and err and "volume_cap" in err:
                state.clip_caps[sym] = max(100.0, clip_cap_for(sym, state.clip_caps) / 2.0)
            if ok:
                if not dry_run:
                    state.accepted_orders += 1
                last_action = f"rebalance {side} {sym}"
        state.last_rebalance_ts = now

    # heartbeat
    hb = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "equity": equity,
        "cash": cash,
        "buying_power": buying_power,
        "positions": {k: v.qty for k, v in positions.items()},
        "fills_estimate": state.fills_estimate,
        "accepted_orders": state.accepted_orders,
        "last_action": last_action,
        "scores": scores,
        "stand_down": stand_down_active(state, now),
        "stand_down_reason": state.stand_down_reason,
    }
    write_heartbeat(hb)
    log_json({"ts": hb["ts"], "equity": equity, "fills": state.fills_estimate, "action": last_action, "scores": scores})
    save_state(state)

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    base_url = env_str("PREDICTED_API_URL") or env_str("CT_API_URL") or "https://api.predicted.gg"
    api_key = required_env("CT_API_KEY")
    commit8_raw = env_str("RACE_COMMIT8", "00000000").lower()
    if not COMMIT8_RE.match(commit8_raw):
        commit8_raw = "00000000"
    symbols = [s.strip() for s in env_str("TRADE_SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()]
    symbols = symbols[:4]
    allow_short = env_str("ALLOW_SHORT", "1") == "1"
    dry_run = env_bool("DRY_RUN")
    run_once = env_bool("ONCE")
    poll_sec = max(10, env_int("POLL_INTERVAL_SEC", 60))
    price_feed_url = env_str("PRICE_FEED_URL")
    reference_prices = {}
    raw_rp = env_str("REFERENCE_PRICES")
    if raw_rp:
        try:
            if raw_rp.startswith("{"):
                parsed = json.loads(raw_rp)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        reference_prices[str(k).strip()] = float(v)
            else:
                for pair in raw_rp.split(","):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        reference_prices[k.strip()] = float(v.strip())
        except Exception:
            reference_prices = {}
    ref_single_raw = env_str("REFERENCE_PRICE")
    reference_price = float(ref_single_raw) if ref_single_raw else None
    if reference_price is not None and (not math.isfinite(reference_price) or reference_price <= 0):
        reference_price = None

    state = load_state()
    if state.bot_start_ts <= 0:
        state.bot_start_ts = utc_now()

    # reconcile
    try:
        reconcile_order_counter(state, base_url, api_key)
    except Exception as exc:
        log_line(f"reconcile counter failed: {exc}")
    try:
        fills = fetch_fills_count(base_url, api_key)
        state.fills_estimate = max(state.fills_estimate, fills)
    except Exception as exc:
        log_line(f"reconcile fills failed: {exc}")

    save_state(state)

    instrument_map = fetch_instrument_map(base_url, api_key, symbols)

    config = {
        "base_url": base_url,
        "api_key": api_key,
        "commit8": commit8_raw,
        "symbols": symbols,
        "allow_short": allow_short,
        "dry_run": dry_run,
        "price_feed_url": price_feed_url,
        "reference_prices": reference_prices,
        "reference_price": reference_price,
        "instrument_map": instrument_map,
        "transport": None,
    }

    print(f"Starting bot symbols={','.join(symbols)} commit8={commit8_raw} dry_run={dry_run}")

    while True:
        try:
            run_cycle(state, config)
        except Exception as exc:
            log_line(f"cycle error: {exc}")
            print(f"cycle error: {exc}", file=sys.stderr)
        if run_once:
            break
        time.sleep(poll_sec)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
