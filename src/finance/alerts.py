"""Price alert engine.

Persists user-defined price alerts (above/below thresholds) to a JSON store
and evaluates them against live-or-injected quotes. Triggered alerts are
timestamped and kept for review; expired alerts are auto-removed.

Storage follows project conventions: atomic JSON writes, advisory file lock,
audit trail entries, and loud failure on malformed data (never silently
reset user rules).
"""

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from finance.jsonstore import (
    PROJECT_ROOT,
    FileLock,
    atomic_write_json,
    resolve_path,
)

DEFAULT_ALERTS = PROJECT_ROOT / "alerts.json"

DIRECTIONS = ("above", "below")
SYMBOL_RE = re.compile(r"^[A-Za-z0-9^.\-]{1,10}$")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _validate_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    if not SYMBOL_RE.match(sym):
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return sym


def load_alerts(db_path: Path | None = None) -> list[dict]:
    """Load and schema-validate the alert store (fails loudly on corruption)."""
    db_path = resolve_path(db_path, DEFAULT_ALERTS)
    if not db_path.exists():
        return []
    try:
        with open(db_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Alert store '{db_path}' is corrupted (invalid JSON): {e}") from e
    if not isinstance(data, list):
        raise ValueError(f"Alert store '{db_path}' must contain a JSON list.")
    for a in data:
        if not isinstance(a, dict) or "id" not in a or "symbol" not in a:
            raise ValueError(f"Alert store '{db_path}' contains a malformed alert entry: {a!r}")
    return data


def save_alerts(alerts: list, db_path: Path | None = None, *, audit: bool = True) -> None:
    db_path = resolve_path(db_path, DEFAULT_ALERTS)
    atomic_write_json(
        db_path,
        alerts,
        audit=audit,
        audit_action="alerts_write",
        audit_detail=f"{len(alerts)} alert(s)",
    )


def _next_id(alerts: list) -> int:
    return max((a.get("id", 0) for a in alerts), default=0) + 1


def add_alert(
    symbol: str,
    direction: str,
    price: float,
    note: str = "",
    expires: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Create a price alert. direction must be 'above' or 'below'; price finite > 0.

    ``expires`` is an optional ISO date (YYYY-MM-DD) after which the alert is
    dropped on the next check.
    """
    symbol = _validate_symbol(symbol)
    if direction not in DIRECTIONS:
        raise ValueError(f"Direction must be one of {DIRECTIONS}, got {direction!r}.")
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ValueError("Price must be a number.") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Price must be a finite number greater than zero.")
    if expires is not None:
        try:
            datetime.strptime(expires, "%Y-%m-%d")
        except ValueError:
            raise ValueError("expires must be a date in YYYY-MM-DD format.") from None

    with FileLock(resolve_path(db_path, DEFAULT_ALERTS)):
        alerts = load_alerts(db_path)
        alert = {
            "id": _next_id(alerts),
            "symbol": symbol,
            "direction": direction,
            "price": float(price),
            "note": str(note or ""),
            "expires": expires,
            "created": _now(),
            "triggered": None,
            "triggered_price": None,
        }
        alerts.append(alert)
        save_alerts(alerts, db_path)
    return alert


def list_alerts(db_path: Path | None = None, include_triggered: bool = False) -> list[dict]:
    alerts = load_alerts(resolve_path(db_path, DEFAULT_ALERTS))
    if include_triggered:
        return alerts
    return [a for a in alerts if a.get("triggered") is None]


def remove_alert(alert_id: int, db_path: Path | None = None) -> dict | None:
    """Remove an alert by id. Returns the removed alert or None."""
    db_path = resolve_path(db_path, DEFAULT_ALERTS)
    try:
        alert_id = int(alert_id)
    except (TypeError, ValueError):
        raise ValueError("Alert id must be an integer.") from None
    with FileLock(db_path):
        alerts = load_alerts(db_path)
        kept = [a for a in alerts if a.get("id") != alert_id]
        if len(kept) == len(alerts):
            return None
        removed = [a for a in alerts if a.get("id") == alert_id][0]
        save_alerts(kept, db_path)
    return removed


def evaluate_alert(alert: dict, price: float) -> bool:
    """Pure trigger logic: 'above' fires when price >= threshold; 'below' when price <= threshold."""
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ValueError("Price must be a number.") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Price must be a finite number greater than zero.")
    if alert["direction"] == "above":
        return price >= float(alert["price"])
    return price <= float(alert["price"])


def _quote(symbol: str) -> float:
    """Fetch the latest close for a symbol (split/dividend-adjusted)."""
    from finance.stock_data import fetch_daily

    df = fetch_daily(symbol, period="5d")
    if df is None or df.empty:
        raise ValueError(f"No price data returned for '{symbol}'.")
    return float(df["adjusted_close"].iloc[-1])


def check_alerts(
    prices: dict | None = None,
    db_path: Path | None = None,
    fetch: bool = True,
) -> dict:
    """Evaluate all un-triggered alerts against the given (or fetched) prices.

    Args:
        prices: Optional {symbol: price} mapping to evaluate against (offline /
            test injection). Missing symbols are fetched when ``fetch=True``.
        fetch: Whether to fetch quotes for alerts not covered by ``prices``.

    Returns:
        {"triggered": [...], "still_active": [...], "expired": [...], "errors": [...]}
    """
    db_path = resolve_path(db_path, DEFAULT_ALERTS)
    prices = dict(prices or {})
    triggered, still_active, expired, errors = [], [], [], []

    with FileLock(db_path):
        alerts = load_alerts(db_path)
        today = datetime.now(timezone.utc).date().isoformat()
        for alert in list(alerts):
            if alert.get("triggered") is not None:
                continue
            if alert.get("expires") and alert["expires"] < today:
                expired.append(alert)
                alerts.remove(alert)
                continue
            symbol = alert["symbol"]
            try:
                if symbol not in prices:
                    if not fetch:
                        raise ValueError(f"No injected price for '{symbol}'.")
                    prices[symbol] = _quote(symbol)
                price = float(prices[symbol])
                if not math.isfinite(price) or price <= 0:
                    raise ValueError(f"Invalid price for '{symbol}': {prices[symbol]!r}")
            except Exception as e:
                errors.append({"symbol": symbol, "alert_id": alert["id"], "error": str(e)})
                continue
            if evaluate_alert(alert, price):
                alert["triggered"] = _now()
                alert["triggered_price"] = round(price, 6)
                triggered.append(alert)

        save_alerts(alerts, db_path)
        still_active = [a for a in alerts if a.get("triggered") is None]

    return {
        "triggered": triggered,
        "still_active": still_active,
        "expired": expired,
        "errors": errors,
    }
