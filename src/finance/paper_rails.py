"""Paper exit rails: viability audit for dark-horse paper tickets.

Implements the automated subset of the paper-tracking exit rails adopted
2026-11-04 (episode #38): DROP a paper ticket on any of the computable
triggers.

Automated rails
---------------
- **Rail 1 - ATR stop breach:** price below the ratcheting 3x14 ATR trailing
  stop (single shared engine ``risk_guardrails.atr_trailing_stop`` via
  ``exits.current_stop``).
- **Rail 2 - Fast veto:** pruner hard-veto rules - death cross below the
  200DMA, or 6-month relative strength more than 10pp behind SPY
  (``pruner.compute_fast_metrics`` + ``pruner.fast_veto_reasons``).
- **Rail 5 - Fundamental veto:** PEG > 3.5, debt trap, or growth decay with
  forward P/E > 25 (``pruner.fundamental_veto_reasons``).

Manual rails (reported, never judged here)
-------------------------------------------
- **Rail 3 - sector Bearish Rotation 2+ consecutive weeks.**
- **Rail 4 - quarterly gate battery hard-fail on both legs.**
- **Rail 6 - ~90-day time box without graduating or renewing signals.**

Read-only by construction: this module never mutates the ledger and never
touches real-money positions. It answers "is this paper ticket still
viable?" so the user can act - it does not act.
"""

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from finance.exits import current_stop
from finance.paper_trading import load_ledger

RAIL_ATR_STOP = "rail_1_atr_stop"
RAIL_FAST_VETO = "rail_2_fast_veto"
RAIL_FUNDAMENTAL = "rail_5_fundamental_veto"

AUTOMATED_RAILS = (RAIL_ATR_STOP, RAIL_FAST_VETO, RAIL_FUNDAMENTAL)

MANUAL_RAILS = {
    "rail_3_sector_rotation": "Sector in Bearish Rotation 2+ consecutive weeks",
    "rail_4_gate_battery": "Quarterly gate battery hard-fail on BOTH legs",
    "rail_6_time_box": "~90 days / two gate cycles without graduating or renewing",
}

ATR_MULTIPLE = 3.0
BENCHMARK = "SPY"
TIME_BOX_DAYS = 90


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value: Any) -> Optional[datetime]:
    """Parse a ledger fill timestamp (ISO 8601) into an aware datetime."""
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _first_fill_ts(fills: List[Dict[str, Any]], symbol: str) -> Optional[datetime]:
    """Earliest BUY timestamp for a symbol (open date for the time box)."""
    stamps = []
    for fill in fills or []:
        if not isinstance(fill, dict):
            continue
        if str(fill.get("symbol", "")).upper() != symbol.upper():
            continue
        if str(fill.get("action", "")).upper() != "BUY":
            continue
        stamp = _parse_ts(fill.get("ts"))
        if stamp is not None:
            stamps.append(stamp)
    return min(stamps) if stamps else None


def _days_held(opened: Optional[datetime], now: Optional[datetime] = None) -> Optional[int]:
    if opened is None:
        return None
    now = now or _now()
    return max(0, (now - opened).days)


def evaluate_ticket(
    symbol: str,
    shares: float,
    avg_price: float,
    df: pd.DataFrame,
    benchmark_df: Optional[pd.DataFrame] = None,
    info: Optional[Dict[str, Any]] = None,
    opened: Optional[datetime] = None,
    now: Optional[datetime] = None,
    atr_multiple: float = ATR_MULTIPLE,
) -> Dict[str, Any]:
    """Evaluate one paper ticket against the automated rails.

    ``df`` must be a normalized daily frame with an ``adjusted_close``
    column (stock_data.fetch_daily output). ``info`` is the fundamentals
    dict; when omitted the fundamental rail is reported as not evaluated
    rather than silently passing.
    """
    from finance.pruner import compute_fast_metrics, fast_veto_reasons, fundamental_veto_reasons

    if df is None or df.empty:
        raise ValueError(f"No price data for {symbol}.")
    if "adjusted_close" not in df.columns:
        raise ValueError("Price data must include an adjusted_close column.")

    price = float(df["adjusted_close"].iloc[-1])

    # Rail 1: ratcheting ATR trailing stop (single shared engine).
    stop = current_stop(df, atr_multiple=atr_multiple)
    stop_breached = bool(stop is not None and price < stop)

    # Rail 2: pruner fast veto (death cross / 6M relative strength).
    metrics = compute_fast_metrics(df, benchmark_df=benchmark_df)
    fast_reasons = list(fast_veto_reasons(metrics))

    # Rail 5: fundamental veto. Missing fundamentals never veto.
    fundamental_reasons = list(fundamental_veto_reasons(info or {}))
    fundamentals_checked = bool(info)

    days_held = _days_held(opened, now=now)
    time_box_breached = bool(days_held is not None and days_held >= TIME_BOX_DAYS)

    breaches: List[str] = []
    if stop_breached:
        breaches.append(RAIL_ATR_STOP)
    if fast_reasons:
        breaches.append(RAIL_FAST_VETO)
    if fundamental_reasons:
        breaches.append(RAIL_FUNDAMENTAL)

    cost = float(shares) * float(avg_price)
    market_value = float(shares) * price
    pnl = market_value - cost

    return {
        "symbol": symbol.upper(),
        "shares": float(shares),
        "avg_price": float(avg_price),
        "price": round(price, 4),
        "stop": round(stop, 4) if stop is not None else None,
        "stop_breached": stop_breached,
        "market_value": round(market_value, 2),
        "pnl": round(pnl, 2),
        "pnl_pct": round((pnl / cost) * 100, 2) if cost > 0 else 0.0,
        "days_held": days_held,
        "fast_veto_reasons": fast_reasons,
        "fundamental_veto_reasons": fundamental_reasons,
        "fundamentals_checked": fundamentals_checked,
        "time_box_breached": time_box_breached,
        "breaches": breaches,
        "status": "DROP" if breaches else ("TIME_BOX" if time_box_breached else "HOLD"),
        "manual_rails": list(MANUAL_RAILS.keys()),
    }


def evaluate_paper_book(
    db_path=None,
    fetch_df: Optional[Callable[[str], pd.DataFrame]] = None,
    fetch_info: Optional[Callable[[str], Dict[str, Any]]] = None,
    benchmark: str = BENCHMARK,
    atr_multiple: float = ATR_MULTIPLE,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Evaluate every open paper position against the automated rails.

    Per-symbol isolation: one bad frame never kills the audit. Symbols with
    no price data are reported as errors and never valued at zero.
    """
    from finance.stock_data import fetch_daily

    fetch_df = fetch_df or (lambda sym: fetch_daily(sym, period="1y"))
    fetch_info = fetch_info or (lambda sym: None)

    ledger = load_ledger(db_path=db_path)
    positions = ledger.get("positions", {})
    fills = ledger.get("fills", [])

    benchmark_df: Optional[pd.DataFrame] = None
    try:
        benchmark_df = fetch_df(benchmark)
    except Exception:  # noqa: BLE001 - benchmark is optional for rail 2
        benchmark_df = None

    rows: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for symbol, pos in sorted(positions.items()):
        try:
            df = fetch_df(symbol)
            info = fetch_info(symbol)
            row = evaluate_ticket(
                symbol=symbol,
                shares=float(pos["shares"]),
                avg_price=float(pos["avg_price"]),
                df=df,
                benchmark_df=benchmark_df,
                info=info,
                opened=_first_fill_ts(fills, symbol),
                now=now,
                atr_multiple=atr_multiple,
            )
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            errors.append({"symbol": symbol.upper(), "error": f"{type(e).__name__}: {e}"})
            continue
        rows.append(row)

    drops = [r for r in rows if r["status"] == "DROP"]
    time_box = [r for r in rows if r["status"] == "TIME_BOX"]
    return {
        "cash": round(float(ledger.get("cash", 0.0)), 2),
        "positions": rows,
        "drops": [r["symbol"] for r in drops],
        "time_box": [r["symbol"] for r in time_box],
        "holds": [r["symbol"] for r in rows if r["status"] == "HOLD"],
        "errors": errors,
        "manual_rails": MANUAL_RAILS,
        "evaluated_at": (now or _now()).isoformat(),
    }
