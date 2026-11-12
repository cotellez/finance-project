"""Exit planner & portfolio risk manager.

Two skills in one module:

- ``exit_plan`` answers HOW to leave a position: a ratcheting ATR trailing
  stop (existing risk_guardrails engine), staged scale-out tranches, hard
  invalidation rules, and risk math (R = price - stop, R multiple for the
  position).
- ``portfolio_risk`` answers HOW MUCH risk the book is carrying right now:
  portfolio heat (sum of open risk to stops as % of account), per-position
  risk contributions, 95% historical VaR on the whole book, and the
  existing concentration caps (25% single stock / 90% ETF).

Both produce plans/measurements only. They never execute orders and never
override the January gate battery or existing guardrails.
"""

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from finance.risk_guardrails import atr_trailing_stop, calculate_atr, calculate_var

HEAT_CAP_PCT = 3.0
SCALE_TRANCHE_ATR = (2.0, 4.0)  # scale-out anchors above entry/current price
SCALE_TRANCHE_PCT = (0.33, 0.33)  # fraction of position sold at each anchor
EARNINGS_CUSHION_DAYS = 5


def _now():
    return datetime.now(timezone.utc).isoformat()


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def current_stop(df: pd.DataFrame, atr_multiple: float = 3.0) -> float | None:
    """Shared single-engine helper: latest ATR trailing stop value.

    The daily-review health section, the risk dashboard, and the exit planner
    all read stops through this module so there is exactly one stop engine
    (risk_guardrails.atr_trailing_stop) across the codebase.
    """
    stops = atr_trailing_stop(df, atr_multiple=atr_multiple)
    last = _num(stops["trailing_stop"].iloc[-1])
    return last


def exit_plan(df: pd.DataFrame, shares: float, cost_basis: float, *, atr_multiple: float = 3.0) -> dict:
    """Staged exit plan for one holding: stop, scale-outs, invalidation, risk math.

    ``cost_basis`` is per-share. Requires a normalized daily frame
    (stock_data.fetch_daily output) with >= 60 bars of history.
    """
    if len(df) < 60:
        raise ValueError(f"Need >= 60 bars for an exit plan; got {len(df)}.")
    try:
        shares = float(shares)
        cost_basis = float(cost_basis)
    except (TypeError, ValueError):
        raise ValueError("shares and cost_basis must be numbers.") from None
    if not (math.isfinite(shares) and shares > 0 and math.isfinite(cost_basis) and cost_basis > 0):
        raise ValueError("shares and cost_basis must be finite and positive.")

    price = df["adjusted_close"].astype(float)
    last = _num(price.iloc[-1])
    if last is None:
        raise ValueError("Last adjusted close is not a finite number.")
    atr = _num(calculate_atr(df).iloc[-1])
    stop = current_stop(df, atr_multiple=atr_multiple)
    if stop is None or atr is None:
        raise ValueError("Could not compute ATR trailing stop for this frame.")

    open_risk = max(0.0, (last - stop)) * shares
    pl_per_share = last - cost_basis
    r_multiple = (pl_per_share / (last - stop)) if (last - stop) > 0 else None

    tranches = []
    remaining = shares
    for mult, frac in zip(SCALE_TRANCHE_ATR, SCALE_TRANCHE_PCT):
        take = round(min(remaining, shares * frac), 4)
        if take > 0:
            tranches.append(
                {
                    "sell_shares": take,
                    "trigger": last + mult * atr,
                    "note": f"scale out {frac*100:.0f}% at +{mult:g}x ATR",
                }
            )
            remaining -= take
    runner = {
        "sell_shares": round(remaining, 4),
        "trigger": "trailing stop (ratchet up, never down)",
        "note": "runner exits at the ATR trailing stop",
    }

    state = "losing" if pl_per_share < 0 else ("recovering" if last < cost_basis * 1.05 else "profitable")
    stop_breached = last < stop
    if stop_breached:
        action = "HARD INVALIDATION: price is already below the ratcheted stop - exit per your rules."
    elif state == "profitable":
        action = "Hold runner with ratcheting stop; scale out into strength per tranches."
    elif state == "recovering":
        action = "Tighten attention: hold only while the trailing stop stays below price; no adds."
    else:
        action = "Position under pressure: respect the stop; do not average down without a gate pass."

    return {
        "price": last,
        "cost_basis": cost_basis,
        "unrealized_pl": round(pl_per_share * shares, 2),
        "atr14": round(atr, 4),
        "stop": round(stop, 4),
        "open_risk_dollars": round(open_risk, 2),
        "r_multiple": round(r_multiple, 2) if r_multiple is not None else None,
        "state": state,
        "stop_breached": stop_breached,
        "action": action,
        "scale_outs": tranches,
        "runner": runner,
        "rules": [
            "Hard invalidation: exit everything on a daily close below the stop.",
            "Stops ratchet up with price and never down.",
            "Plan only - never executes orders.",
        ],
    }


def portfolio_risk(holdings: list[dict], price_frames: dict[str, pd.DataFrame]) -> dict:
    """Portfolio-level risk: heat, per-position open risk, 95% book VaR, caps.

    ``price_frames`` maps symbol -> normalized daily frame (fetch_daily).
    Missing frames fail loudly (positions without price data must not be
    silently valued at zero).
    """
    total_value = 0.0
    positions = []
    for h in holdings:
        sym = str(h.get("symbol", "")).upper().strip()
        df = price_frames.get(sym)
        if df is None or df.empty:
            raise ValueError(f"No price data for {sym}; refusing to value it at zero.")
        shares = float(h["shares"])
        cost = _num(h.get("cost_basis"))
        price = _num(df["adjusted_close"].iloc[-1])
        if price is None:
            raise ValueError(f"Last price for {sym} is not a finite number.")
        total_value += price * shares
        positions.append({"symbol": sym, "shares": shares, "price": price, "cost_basis": cost, "df": df})

    if total_value <= 0:
        raise ValueError("Portfolio value computed as <= 0; check price data.")

    rows = []
    total_heat = 0.0
    for p in positions:
        stop = current_stop(p["df"])
        if stop is None:
            raise ValueError(f"Could not compute trailing stop for {p['symbol']}.")
        risk = max(0.0, p["price"] - stop) * p["shares"]
        total_heat += risk
        weight = (p["price"] * p["shares"]) / total_value
        rows.append(
            {
                "symbol": p["symbol"],
                "weight": round(weight, 4),
                "stop": round(stop, 4),
                "open_risk_dollars": round(risk, 2),
                "open_risk_pct": round(risk / total_value * 100, 2),
            }
        )
    heat_pct = total_heat / total_value * 100

    weights = np.array([r["weight"] for r in rows])
    daily_returns = None
    for r in rows:
        rets = price_frames[r["symbol"]]["adjusted_close"].astype(float).pct_change().dropna()
        if daily_returns is None:
            daily_returns = pd.DataFrame({r["symbol"]: rets})
        else:
            daily_returns[r["symbol"]] = rets.reindex(daily_returns.index).fillna(0.0)
    book_returns = (daily_returns * weights).sum(axis=1).dropna()
    var95 = calculate_var(book_returns, confidence=0.95)

    warnings = []
    if heat_pct > HEAT_CAP_PCT:
        warnings.append(f"Portfolio heat {heat_pct:.1f}% exceeds the {HEAT_CAP_PCT:g}% cap - trim or tighten stops.")
    for r in rows:
        if r["weight"] > 0.25 and r["symbol"] not in ("SCHD", "SPY", "SCHB", "VTI", "ITOT", "VOO", "QQQ"):
            warnings.append(f"{r['symbol']} is {r['weight']*100:.0f}% of the book (single-stock cap 25%).")

    return {
        "as_of": _now(),
        "total_value": round(total_value, 2),
        "positions": rows,
        "total_open_risk_dollars": round(total_heat, 2),
        "portfolio_heat_pct": round(heat_pct, 2),
        "heat_cap_pct": HEAT_CAP_PCT,
        "var95_daily": round(var95, 4),
        "var95_daily_dollars": round(var95 * total_value, 2),
        "warnings": warnings,
    }
