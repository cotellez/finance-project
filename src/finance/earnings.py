"""Earnings analyst: surprise history, revision trends, blackout status.

Combines three views of a symbol's earnings picture into one report:

- Surprise history: last N quarters of EPS actual vs estimate (beat/miss
  streak, average surprise size) from yfinance's earnings history.
- Revision trend: how the forward EPS estimates have drifted over the past
  ~90 days (upgrades vs downgrades) - drifting up is constructive, drifting
  down is a red flag heading into a print.
- Blackout status: reuses the existing risk_guardrails machinery
  (fetch_earnings_date + check_earnings_blackout) so every module agrees on
  when trading around earnings is off-limits.

Report only. It never executes anything and never overrides gates.
"""

from datetime import date, datetime

import pandas as pd

from finance.risk_guardrails import check_earnings_blackout, fetch_earnings_date

MAX_QUARTERS = 8


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def summarize_surprises(rows: list[dict]) -> dict:
    """Pure: score a list of {'quarter', 'estimate', 'actual'} rows (oldest first)."""
    cleaned = []
    for r in rows:
        est, act = _num(r.get("estimate")), _num(r.get("actual"))
        if est is None or act is None:
            continue
        cleaned.append({"quarter": str(r.get("quarter", "")), "estimate": est, "actual": act})
    if not cleaned:
        raise ValueError("No valid earnings-surprise rows (need finite estimate & actual).")
    cleaned = cleaned[-MAX_QUARTERS:]
    beats = [c for c in cleaned if c["actual"] > c["estimate"]]
    misses = [c for c in cleaned if c["actual"] < c["estimate"]]
    inline = [c for c in cleaned if c["actual"] == c["estimate"]]

    surprises = [c["actual"] / c["estimate"] - 1 for c in cleaned if abs(c["estimate"]) > 1e-9]
    streak = 0
    for c in reversed(cleaned):
        if c["actual"] > c["estimate"]:
            if streak < 0:
                break
            streak += 1
        elif c["actual"] < c["estimate"]:
            if streak > 0:
                break
            streak -= 1
        else:
            break
    return {
        "quarters": len(cleaned),
        "beats": len(beats),
        "misses": len(misses),
        "inline": len(inline),
        "beat_rate": len(beats) / len(cleaned),
        "avg_surprise_pct": (sum(surprises) / len(surprises)) if surprises else None,
        "streak": streak,  # positive = consecutive beats, negative = consecutive misses
        "rows": [
            {
                "quarter": c["quarter"],
                "estimate": c["estimate"],
                "actual": c["actual"],
                "surprise_pct": round((c["actual"] / c["estimate"] - 1) * 100, 2) if abs(c["estimate"]) > 1e-9 else None,
            }
            for c in cleaned
        ],
    }


def revision_summary(trend: pd.DataFrame) -> dict:
    """Pure: summarize a yfinance eps_trend frame.

    Real yfinance layout: index (rows) = estimate periods ('0q', '+1q', '0y',
    '+1y'); columns = time drift ['current', '7daysAgo', '30daysAgo',
    '60daysAgo', '90daysAgo', 'currency']. For each period we compare the
    current estimate against the 90-days-ago estimate.
    """
    if not isinstance(trend, pd.DataFrame) or trend.empty:
        raise ValueError("eps_trend frame is empty or not a DataFrame.")
    time_cols = [c for c in ("current", "7daysAgo", "30daysAgo", "60daysAgo", "90daysAgo") if c in trend.columns]
    if "current" not in time_cols or "90daysAgo" not in time_cols:
        raise ValueError(
            f"eps_trend frame lacks 'current'/'90daysAgo' drift columns: {list(trend.columns)}"
        )
    revisions = []
    for period in trend.index:
        now = _num(trend.loc[period, "current"])
        past = _num(trend.loc[period, "90daysAgo"])
        if now is None or past is None:
            continue
        if now == past:
            direction = "flat"
        elif now > past:
            direction = "up"
        else:
            direction = "down"
        change_pct = ((now - past) / abs(past) * 100) if abs(past) > 1e-9 else None
        revisions.append({"horizon": str(period), "now": now, "past_90d": past, "direction": direction, "change_pct": change_pct})
    if not revisions:
        raise ValueError("eps_trend frame lacks usable estimate rows.")
    ups = sum(1 for r in revisions if r["direction"] == "up")
    downs = sum(1 for r in revisions if r["direction"] == "down")
    verdict = "mixed" if ups and downs else ("upgrades" if ups else ("downgrades" if downs else "flat"))
    return {"revisions": revisions, "ups": ups, "downs": downs, "verdict": verdict}


def _earnings_history(symbol: str) -> list[dict]:
    import yfinance as yf

    df = yf.Ticker(symbol).earnings_history
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise ValueError(f"No earnings history available for {symbol}.")
    rows = []
    for q, row in df.iterrows():
        est = _num(row.get("epsEstimate"))
        act = _num(row.get("epsActual"))
        if est is None or act is None:
            continue
        quarter = str(q)
        if hasattr(q, "strftime"):
            quarter = q.strftime("%Y-%m-%d")
        rows.append({"quarter": quarter, "estimate": est, "actual": act})
    if not rows:
        raise ValueError(f"Earnings history for {symbol} lacks usable estimate/actual rows.")
    return rows


def _eps_trend(symbol: str) -> pd.DataFrame:
    import yfinance as yf

    trend = yf.Ticker(symbol).eps_trend
    if not isinstance(trend, pd.DataFrame) or trend.empty:
        raise ValueError(f"No EPS revision trend available for {symbol}.")
    return trend


def earnings_report(symbol: str) -> dict:
    """Full report: surprise history + revision trend + blackout status."""
    symbol = str(symbol).upper().strip()
    surprises = summarize_surprises(_earnings_history(symbol))
    revisions = revision_summary(_eps_trend(symbol))
    next_date = fetch_earnings_date(symbol)
    blackout = None
    if next_date:
        blackout = check_earnings_blackout(symbol, next_date)
    return {
        "symbol": symbol,
        "surprises": surprises,
        "revisions": revisions,
        "next_earnings_date": next_date,
        "blackout": blackout,
        "as_of": datetime.now().isoformat(),
    }
