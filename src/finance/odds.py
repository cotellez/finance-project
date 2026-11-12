"""Time Machine: historical odds for a symbol's current market state.

Given the state a symbol is in RIGHT NOW (trend vs SMA200, RSI bucket,
volatility regime), this module searches the symbol's own history for every
past day that looked the same and reports what actually happened afterward:
forward-return distribution at 5/10/20/63 trading-day horizons (win rate,
median, percentiles, best/worst).

This is a conditional-probability analog engine over one symbol's own price
history. It is NOT a prediction and never executes anything: small samples
are flagged, and gates/risk guardrails still govern anything real.
"""

import numpy as np
import pandas as pd

from finance.indicators import calculate_rsi, calculate_sma, calculate_volatility

HORIZONS = (5, 10, 20, 63)
MIN_ANALOGS = 30
MIN_TOTAL_BARS = 260

RSI_BUCKETS = ("<30", "30-70", ">70")
TRENDS = ("up", "down")
VOL_REGIMES = ("hi", "lo")


def _rsi_bucket(value: float) -> str:
    if pd.isna(value):
        return "na"
    if value < 30:
        return "<30"
    if value > 70:
        return ">70"
    return "30-70"


def build_states(df: pd.DataFrame) -> pd.DataFrame:
    """Per-bar state buckets: trend / rsi / vol_regime (no lookahead inputs)."""
    price = df["adjusted_close"].astype(float)
    sma200 = calculate_sma(df, window=200)
    rsi = calculate_rsi(df, window=14)
    vol20 = calculate_volatility(df, window=20)
    vol_med = vol20.rolling(window=252, min_periods=63).median()

    states = pd.DataFrame(index=df.index)
    states["trend"] = np.where(price > sma200, "up", "down")
    states["rsi_bucket"] = [_rsi_bucket(v) for v in rsi]
    states["vol_regime"] = np.where(vol20 > vol_med, "hi", "lo")
    return states


def current_state(df: pd.DataFrame) -> dict:
    """The state a symbol is in as of its last bar."""
    if len(df) < MIN_TOTAL_BARS:
        raise ValueError(
            f"Need >= {MIN_TOTAL_BARS} bars for the time machine; got {len(df)}."
        )
    row = build_states(df).iloc[-1]
    return {
        "trend": str(row["trend"]),
        "rsi_bucket": str(row["rsi_bucket"]),
        "vol_regime": str(row["vol_regime"]),
    }


def _forward_returns(price: pd.Series, horizon: int, mask: np.ndarray) -> np.ndarray:
    """Returns at t+horizon for bars where mask is True and t+horizon exists."""
    values = price.to_numpy()
    n = len(values)
    out = []
    for t in np.flatnonzero(mask):
        if t + horizon < n:
            out.append(values[t + horizon] / values[t] - 1.0)
    return np.asarray(out, dtype=float)


def _stats(returns: np.ndarray) -> dict:
    if len(returns) < MIN_ANALOGS:
        return {"n": int(len(returns)), "sufficient": False}
    return {
        "n": int(len(returns)),
        "sufficient": True,
        "win_rate": float(np.mean(returns > 0)),
        "mean": float(np.mean(returns)),
        "median": float(np.median(returns)),
        "p10": float(np.percentile(returns, 10)),
        "p25": float(np.percentile(returns, 25)),
        "p75": float(np.percentile(returns, 75)),
        "p90": float(np.percentile(returns, 90)),
        "best": float(np.max(returns)),
        "worst": float(np.min(returns)),
    }


def historical_odds(
    df: pd.DataFrame,
    horizons: tuple[int, ...] = HORIZONS,
    state: dict | None = None,
) -> dict:
    """Odds for a state (default: the most recent bar's state) across horizons.

    No lookahead: for horizon h, the last h bars can never serve as analog
    starting points because their forward window is incomplete.
    """
    if len(df) < MIN_TOTAL_BARS:
        raise ValueError(
            f"Need >= {MIN_TOTAL_BARS} bars for the time machine; got {len(df)}."
        )
    states = build_states(df)
    if state is None:
        state = {
            "trend": str(states["trend"].iloc[-1]),
            "rsi_bucket": str(states["rsi_bucket"].iloc[-1]),
            "vol_regime": str(states["vol_regime"].iloc[-1]),
        }
    for key in ("trend", "rsi_bucket", "vol_regime"):
        if key not in state:
            raise ValueError(f"State override missing key: {key}")
    mask = (
        (states["trend"] == state["trend"])
        & (states["rsi_bucket"] == state["rsi_bucket"])
        & (states["vol_regime"] == state["vol_regime"])
    ).to_numpy()
    price = df["adjusted_close"].astype(float)
    return {
        "state": dict(state),
        "odds": {str(h): _stats(_forward_returns(price, int(h), mask)) for h in horizons},
    }


def time_machine(symbol: str, horizons: tuple[int, ...] = HORIZONS) -> dict:
    """Convenience: fetch and compute odds for one live symbol (network path)."""
    from finance.stock_data import fetch_daily

    df = fetch_daily(symbol, period="5y")
    odds = historical_odds(df, horizons=horizons)
    return {"symbol": str(symbol).upper().strip(), **odds}
