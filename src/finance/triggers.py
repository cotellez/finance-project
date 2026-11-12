"""Chart scanner & entry timer.

The chart scanner classifies WHAT setup a symbol is in (pullback-to-MA,
breakout, breakout-retest, washout) using only price/volume evidence. The
entry timer answers WHEN and HOW to act on a setup: limit zone, stop, invalidation,
confirmation, and size math. Both operate on a normalized daily OHLCV frame
(stock_data.fetch_daily output) and are fully offline-testable.

This module produces levels and plans only. It never executes orders and is
not a prediction oracle: setups are conditional states, and the January gate
battery / risk guardrails still govern anything that touches real money.
"""

import math
from datetime import datetime, timezone

import pandas as pd

from finance.indicators import calculate_rsi, calculate_sma
from finance.risk_guardrails import calculate_atr

MIN_BARS = 220
SETUP_NAMES = ("pullback_to_ma", "breakout", "breakout_retest", "washout")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _num(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def validate_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Validate the OHLCV frame (fail loudly; never scan garbage)."""
    if df is None or df.empty:
        raise ValueError("Empty price frame: nothing to scan.")
    required = {"adjusted_close", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Price frame missing columns: {sorted(missing)}")
    return df


def detect_setups(df: pd.DataFrame) -> dict:
    """Classify the current chart state. Returns {"symbol"-agnostic set of setups}.

    Keys of the returned dict: {"setups": [name, ...], "evidence": {name: {...}},
    "as_of": last bar index}. A symbol can hold multiple concurrent setups
    (e.g., pullback_to_ma inside a longer-term breakout-retest).
    """
    df = validate_frame(df)
    if len(df) < MIN_BARS:
        raise ValueError(f"Need >= {MIN_BARS} bars of daily data for scan; got {len(df)}.")

    close = df["adjusted_close"]
    high, low, vol = df["high"], df["low"], df["volume"]

    sma20 = calculate_sma(df, 20)
    sma50 = calculate_sma(df, 50)
    sma200 = calculate_sma(df, 200)
    rsi = calculate_rsi(df, 14)
    atr = calculate_atr(df, 14)

    last = float(close.iloc[-1])
    ev: dict = {
        "close": round(float(last), 4),
        "rsi14": round(_num(rsi.iloc[-1]), 2),
        "sma20": round(_num(sma20.iloc[-1]), 4),
        "sma50": round(_num(sma50.iloc[-1]), 4),
        "sma200": round(_num(sma200.iloc[-1]), 4),
        "atr14": round(_num(atr.iloc[-1]), 4),
        "as_of": str(df.index[-1]),
    }
    setups: list[str] = []
    evidence: dict[str, dict] = {}

    if None in (ev["rsi14"], ev["sma20"], ev["sma50"], ev["sma200"], ev["atr14"]):
        raise ValueError("Indicator computation returned NaNs; frame may contain bad rows.")

    vol_avg20 = float(vol.iloc[-21:-1].mean())
    vol_ratio = float(vol.iloc[-1]) / vol_avg20 if vol_avg20 > 0 else None

    # 1) pullback_to_ma: uptrend intact, price touched the 20/50 SMA zone, RSI cooled but not broken
    uptrend = last > float(sma200.iloc[-1])
    pull_low = float(low.iloc[-3:].min())
    near_sma20 = abs(pull_low - float(sma20.iloc[-1])) <= 0.005 * float(sma20.iloc[-1])
    near_sma50 = abs(pull_low - float(sma50.iloc[-1])) <= 0.005 * float(sma50.iloc[-1])
    if uptrend and (near_sma20 or near_sma50) and 30.0 <= ev["rsi14"] <= 55.0:
        setups.append("pullback_to_ma")
        evidence["pullback_to_ma"] = {
            "touched": "sma20" if near_sma20 else "sma50",
            "low_3d": round(pull_low, 4),
            "rsi14": ev["rsi14"],
        }

    # 2) breakout: new 60-bar closing high on >= 1.5x average volume
    prior_high60 = float(close.iloc[-61:-1].max())
    if last > prior_high60 and vol_ratio is not None and vol_ratio >= 1.5:
        setups.append("breakout")
        evidence["breakout"] = {
            "prior_high60": round(prior_high60, 4),
            "volume_ratio": round(vol_ratio, 2),
        }

    # 3) breakout_retest: a 60-bar closing high occurred within the last 10 bars
    #    (at least one bar ago), and price is now back within +/- 2% of that level.
    bo_level = None
    n = len(close)
    for i in range(10):
        p = n - 10 + i  # positional index of candidate breakout bar
        if p - 60 < 0:
            continue
        prior_max = float(close.iloc[p - 60 : p].max())
        if float(close.iloc[p]) > prior_max:
            bo_pos, bo_level = p, float(close.iloc[p])
    if bo_level is not None and bo_pos < n - 1:  # breakout must not be today's bar
        if abs(last - bo_level) <= 0.02 * bo_level:
            setups.append("breakout_retest")
            evidence["breakout_retest"] = {
                "breakout_level": round(bo_level, 4),
                "distance_pct": round((last - bo_level) / bo_level * 100, 2),
            }

    # 4) washout: RSI < 30 and not collapsing to new lows (some floor exists)
    low_52w = float(low.iloc[-252:].min())
    if ev["rsi14"] < 30.0 and last >= low_52w * 1.02:
        setups.append("washout")
        evidence["washout"] = {"low_52w": round(low_52w, 4), "rsi14": ev["rsi14"]}

    return {"setups": setups, "evidence": evidence, "as_of": ev["as_of"], "metrics": ev}


def entry_plan(df: pd.DataFrame, setups: dict, portfolio_value: float | None = None, risk_pct: float = 1.0) -> dict:
    """Build the WHEN/HOW card for detected setups (entry timer).

    For each setup, produces: action, limit/trigger zone, stop, invalidation,
    confirmation, and (if portfolio_value given) suggested share count such
    that a stop-out loses ~risk_pct% of the account.
    """
    df = validate_frame(df)
    if not setups.get("setups"):
        return {"status": "no_setup", "note": "No actionable setup detected; nothing timed."}

    atr = _num(calculate_atr(df, 14).iloc[-1])
    if atr is None or atr <= 0:
        raise ValueError("ATR unavailable; cannot build an entry plan.")
    sma20 = _num(calculate_sma(df, 20).iloc[-1])
    sma50 = _num(calculate_sma(df, 50).iloc[-1])
    last = float(df["adjusted_close"].iloc[-1])

    plans = []
    for name in setups["setups"]:
        if name == "pullback_to_ma":
            anchor = sma20 if setups["evidence"]["pullback_to_ma"]["touched"] == "sma20" else sma50
            zone_low, zone_high = anchor - 0.25 * atr, anchor + 0.25 * atr
            plan = {
                "setup": name,
                "action": "limit buy into zone",
                "zone": [round(zone_low, 4), round(zone_high, 4)],
                "stop": round(zone_low - 3 * atr, 4),
                "confirmation": "hold above SMA50 within 3 sessions",
                "invalidation": f"daily close below {zone_low - 3 * atr:.2f}",
            }
        elif name == "breakout":
            level = setups["evidence"]["breakout"]["prior_high60"]
            plan = {
                "setup": name,
                "action": "buy stop above breakout bar",
                "zone": [round(level + 0.1 * atr, 4), round(level + 0.3 * atr, 4)],
                "stop": round(level + 0.1 * atr - 3 * atr, 4),
                "confirmation": "close in upper third of day's range",
                "invalidation": f"close back below {level:.2f}",
            }
        elif name == "breakout_retest":
            level = setups["evidence"]["breakout_retest"]["breakout_level"]
            plan = {
                "setup": name,
                "action": "limit buy at retest level",
                "zone": [round(level - 0.25 * atr, 4), round(level + 0.25 * atr, 4)],
                "stop": round(level - 3 * atr, 4),
                "confirmation": "reclaim of level on volume",
                "invalidation": f"daily close below {level - 3 * atr:.2f}",
            }
        elif name == "washout":
            plan = {
                "setup": name,
                "action": "staged buys with reclaim confirmation",
                "zone": [round(last - atr, 4), round(last, 4)],
                "stop": round(last - 3 * atr, 4),
                "confirmation": "RSI back above 40 AND close above SMA20",
                "invalidation": f"daily close below {last - 3 * atr:.2f} (new leg down)",
            }
        else:  # pragma: no cover
            continue

        if portfolio_value is not None and portfolio_value > 0:
            entry_mid = sum(plan["zone"]) / 2.0
            stop_dist = max(entry_mid - plan["stop"], 1e-9)
            risk_dollars = float(portfolio_value) * (float(risk_pct) / 100.0)
            plan["suggested_risk_dollars"] = round(risk_dollars, 2)
            plan["max_shares_at_mid"] = round(risk_dollars / stop_dist, 2)
        plan["atr14"] = atr
        plan["reference_close"] = round(last, 4)
        plans.append(plan)

    return {"status": "ok", "generated": _now(), "risk_pct": risk_pct, "plans": plans}


def scan_symbol(symbol: str, portfolio_value: float | None = None, risk_pct: float = 1.0) -> dict:
    """Convenience: fetch, scan, and plan for one live symbol (network path)."""
    from finance.stock_data import fetch_daily

    df = fetch_daily(symbol, period="2y")
    setups = detect_setups(df)
    plan = entry_plan(df, setups, portfolio_value=portfolio_value, risk_pct=risk_pct)
    return {"symbol": str(symbol).upper().strip(), "setups": setups, "plan": plan}
