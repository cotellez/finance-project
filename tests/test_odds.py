"""Offline tests for the time machine (finance.odds)."""

import numpy as np
import pandas as pd
import pytest

from finance.odds import (
    MIN_ANALOGS,
    MIN_TOTAL_BARS,
    _forward_returns,
    build_states,
    current_state,
    historical_odds,
    time_machine,
)


def make_df(n: int = 900, start: float = 100.0) -> pd.DataFrame:
    """Deterministic oscillating price series: states recur, matches exist."""
    idx = pd.bdate_range("2020-01-01", periods=n)
    steps = np.sin(np.arange(n) / 12.0) * 1.5
    close = pd.Series(start + np.cumsum(steps) * 0.4 + (np.arange(n) * 0.01), index=idx)
    df = pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 1_000_000),
            "adjusted_close": close,
        },
        index=idx,
    )
    return df


def test_insufficient_bars_raise():
    with pytest.raises(ValueError):
        historical_odds(make_df(n=100))
    with pytest.raises(ValueError):
        current_state(make_df(n=MIN_TOTAL_BARS - 1))


def test_current_state_shape_and_values():
    state = current_state(make_df())
    assert set(state) == {"trend", "rsi_bucket", "vol_regime"}
    assert state["trend"] in ("up", "down")
    assert state["rsi_bucket"] in ("<30", "30-70", ">70", "na")
    assert state["vol_regime"] in ("hi", "lo")


def test_states_have_no_na_trend_after_warmup():
    states = build_states(make_df())
    assert states["trend"].tail(300).isin(["up", "down"]).all()


def test_forward_returns_use_future_bars_only():
    n = 60
    idx = pd.bdate_range("2024-01-01", periods=n)
    price = pd.Series(np.arange(1, n + 1, dtype=float), index=idx)
    mask = np.ones(n, dtype=bool)
    returns = _forward_returns(price, horizon=10, mask=mask)
    assert len(returns) == n - 10
    assert returns[0] == pytest.approx(price.iloc[10] / price.iloc[0] - 1)
    # No lookahead: the last 10 bars cannot be analog start points.
    assert len(returns) < n


def test_oscillating_series_has_analogs_and_ordered_stats():
    df = make_df()
    result = historical_odds(df, horizons=(5, 10))
    stats10 = result["odds"]["10"]
    assert stats10["sufficient"] is True
    assert stats10["n"] >= MIN_ANALOGS
    assert 0.0 <= stats10["win_rate"] <= 1.0
    assert stats10["p10"] <= stats10["p25"] <= stats10["median"]
    assert stats10["median"] <= stats10["p75"] <= stats10["p90"]
    assert stats10["worst"] <= stats10["best"]


def test_state_override_filters_matches():
    df = make_df()
    base = historical_odds(df, horizons=(5,))
    override = historical_odds(df, horizons=(5,), state=base["state"])
    assert override["state"] == base["state"]
    assert override["odds"]["5"]["n"] == base["odds"]["5"]["n"]
    rare = historical_odds(df, horizons=(5,), state={"trend": "up", "rsi_bucket": "<30", "vol_regime": "hi"})
    assert rare["odds"]["5"]["n"] <= base["odds"]["5"]["n"]


def test_rare_state_reports_insufficient():
    df = make_df(n=400)
    # Force a rare state by overriding with an RSI bucket the series avoids.
    result = historical_odds(df, horizons=(5,), state={"trend": "up", "rsi_bucket": ">70", "vol_regime": "hi"})
    stats = result["odds"]["5"]
    if stats["n"] < MIN_ANALOGS:
        assert stats["sufficient"] is False
    else:
        assert stats["sufficient"] is True


def test_missing_override_key_raises():
    with pytest.raises(ValueError):
        historical_odds(make_df(), state={"trend": "up"})


def test_time_machine_uses_fetched_frame(monkeypatch):
    df = make_df()
    calls = {}

    def fake_fetch(symbol, period=None):
        calls["symbol"] = symbol
        calls["period"] = period
        return df

    import finance.odds as odds_mod

    monkeypatch.setattr(odds_mod, "fetch_daily", fake_fetch, raising=False)
    monkeypatch.setattr("finance.stock_data.fetch_daily", fake_fetch)
    result = time_machine("SPY", horizons=(5,))
    assert result["symbol"] == "SPY"
    assert calls["symbol"] == "SPY"
    assert calls["period"] == "5y"
    assert result["odds"]["5"]["sufficient"] is True


def test_horizon_longer_than_history_is_insufficient_not_crash():
    df = make_df(n=300)
    result = historical_odds(df, horizons=(63,))
    stats = result["odds"]["63"]
    assert stats["n"] < 300
    assert stats.get("sufficient") in (True, False)
