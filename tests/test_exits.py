"""Offline tests for exit planner & portfolio risk manager (finance.exits)."""

import numpy as np
import pandas as pd
import pytest

from finance.exits import HEAT_CAP_PCT, exit_plan, portfolio_risk


def make_df(n: int = 120, start: float = 100.0, drift: float = 0.0, vol: float = 0.01, seed: int = 7) -> pd.DataFrame:
    """Synthetic OHLCV frame with controllable trend and noise."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    idx = pd.bdate_range("2024-01-01", periods=n)
    close = pd.Series(start * np.cumprod(1 + rets), index=idx)
    high = close * (1 + 0.005)
    low = close * (1 - 0.005)
    return pd.DataFrame(
        {
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
            "adjusted_close": close,
        },
        index=idx,
    )


def test_exit_plan_requires_enough_bars():
    with pytest.raises(ValueError):
        exit_plan(make_df(n=50), shares=10, cost_basis=100.0)


def test_exit_plan_validates_inputs():
    with pytest.raises(ValueError):
        exit_plan(make_df(), shares=0, cost_basis=100.0)
    with pytest.raises(ValueError):
        exit_plan(make_df(), shares=10, cost_basis=-1)
    with pytest.raises(ValueError):
        exit_plan(make_df(), shares="x", cost_basis=100.0)


def test_exit_plan_profitable_state_scales_out():
    df = make_df(n=200, drift=0.002)  # strong uptrend
    price = float(df["adjusted_close"].iloc[-1])
    plan = exit_plan(df, shares=100, cost_basis=price * 0.8)  # bought 20% lower
    assert plan["state"] == "profitable"
    assert plan["stop"] < price
    assert plan["open_risk_dollars"] >= 0
    assert plan["r_multiple"] > 0
    total_sold = sum(t["sell_shares"] for t in plan["scale_outs"]) + plan["runner"]["sell_shares"]
    assert total_sold == pytest.approx(100)
    anchors = [t["trigger"] for t in plan["scale_outs"]]
    assert anchors[0] < anchors[1]  # 2x ATR anchor below 4x ATR anchor
    assert plan["stop"] < price


def test_exit_plan_losing_state_warns():
    df = make_df(n=200, drift=-0.002)
    price = float(df["adjusted_close"].iloc[-1])
    plan = exit_plan(df, shares=100, cost_basis=price * 1.3)  # bought 30% higher
    assert plan["state"] == "losing"
    if plan["stop_breached"]:
        assert "HARD INVALIDATION" in plan["action"]
    else:
        assert "do not average down" in plan["action"]
    assert plan["unrealized_pl"] < 0


def test_exit_plan_flags_stop_breach():
    df = make_df(n=200, drift=-0.02)  # sharp slide: price far below prior highs
    plan = exit_plan(df, shares=10, cost_basis=100.0)
    if plan["stop"] > plan["price"]:
        assert plan["stop_breached"] is True
        assert "HARD INVALIDATION" in plan["action"]


def test_portfolio_risk_math(tmp_path):
    up = make_df(n=200, drift=0.002, seed=1)
    down = make_df(n=200, drift=-0.002, seed=2)
    frames = {"AAA": up, "BBB": down}
    holdings = [
        {"symbol": "AAA", "shares": 100, "cost_basis": 50.0},
        {"symbol": "BBB", "shares": 100, "cost_basis": 50.0},
    ]
    risk = portfolio_risk(holdings, frames)
    assert risk["total_value"] > 0
    assert len(risk["positions"]) == 2
    assert risk["portfolio_heat_pct"] >= 0
    assert 0 <= risk["var95_daily"] <= 1
    assert risk["var95_daily_dollars"] == pytest.approx(risk["var95_daily"] * risk["total_value"], rel=0.01)
    heat_parts = sum(p["open_risk_dollars"] for p in risk["positions"])
    assert risk["total_open_risk_dollars"] == pytest.approx(heat_parts)


def test_portfolio_risk_missing_frame_fails_loudly():
    up = make_df(n=200, drift=0.002, seed=1)
    with pytest.raises(ValueError):
        portfolio_risk([{"symbol": "AAA", "shares": 10, "cost_basis": 50.0}], {})


def test_portfolio_risk_heat_warning_and_concentration():
    up = make_df(n=200, drift=0.002, seed=3)
    risk = portfolio_risk(
        [{"symbol": "TINY", "shares": 1, "cost_basis": 50.0}], {"TINY": up}
    )
    # Single position book: weight 100% -> concentration warning (not an ETF symbol)
    assert any("single-stock cap 25%" in w for w in risk["warnings"])


def test_heat_cap_is_three_percent():
    assert HEAT_CAP_PCT == 3.0
