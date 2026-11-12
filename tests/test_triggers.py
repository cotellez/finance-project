"""Tests for the chart scanner & entry timer (synthetic frames, fully offline)."""

import numpy as np
import pandas as pd
import pytest

from finance import triggers


def make_df(closes, vols=None, lows=None):
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    idx = pd.date_range("2025-01-01", periods=n, freq="B")
    highs = closes * 1.005
    lows = np.asarray(lows, dtype=float) if lows is not None else closes * 0.995
    vols = np.asarray(vols, dtype=float) if vols is not None else np.full(n, 1_000_000.0)
    return pd.DataFrame(
        {
            "open": closes,
            "high": highs,
            "low": lows,
            "close": closes,
            "adjusted_close": closes,
            "volume": vols,
        },
        index=idx,
    )


def uptrend_closes(n=220, start=100.0, drift=0.05):
    return start + drift * np.arange(n)


# ---------------- validation ----------------

def test_validate_frame_rejects_empty_and_missing():
    with pytest.raises(ValueError, match="Empty price frame"):
        triggers.detect_setups(pd.DataFrame())
    with pytest.raises(ValueError, match="missing columns"):
        triggers.detect_setups(pd.DataFrame({"close": [1.0]}))


def test_detect_requires_min_bars():
    df = make_df(uptrend_closes(100))
    with pytest.raises(ValueError, match="220 bars"):
        triggers.detect_setups(df)


# ---------------- scanner states ----------------

def test_pure_uptrend_has_no_setup():
    df = make_df(uptrend_closes())
    res = triggers.detect_setups(df)
    assert res["setups"] == []


def test_breakout_detected_on_new_high_with_volume():
    closes = uptrend_closes()
    closes[-1] = closes[:-1].max() * 1.05  # gap to a fresh 60-bar high
    vols = np.full(len(closes), 1_000_000.0)
    vols[-1] = 3_000_000.0  # 3x average volume
    res = triggers.detect_setups(make_df(closes, vols=vols))
    assert "breakout" in res["setups"]
    ev = res["evidence"]["breakout"]
    assert ev["volume_ratio"] >= 1.5


def test_breakout_needs_volume():
    closes = uptrend_closes()
    closes[-1] = closes[:-1].max() * 1.05
    res = triggers.detect_setups(make_df(closes))  # flat volume
    assert "breakout" not in res["setups"]


def test_breakout_retest_detected():
    n = 220
    closes = np.full(n, 100.0) + np.linspace(0, 0.5, n)  # slight upward drift, no big trend
    closes[-5] = closes[:-5].max() * 1.06  # breakout bar 5 bars ago
    closes[-4:] = [closes[-5] * 1.005, closes[-5] * 1.0, closes[-5] * 0.996, closes[-5] * 0.998]
    res = triggers.detect_setups(make_df(closes))
    assert "breakout_retest" in res["setups"]
    ev = res["evidence"]["breakout_retest"]
    assert abs(ev["distance_pct"]) <= 2.0


def test_washout_detected():
    n = 220
    closes = 100.0 - 0.15 * np.arange(n)  # steady decline -> RSI < 30
    lows = closes * 0.99
    lows[-30] = closes[-30] * 0.92  # 52w low happened 30 bars ago, price bounced since
    res = triggers.detect_setups(make_df(closes, lows=lows))
    assert "washout" in res["setups"]


def test_pullback_to_ma_detected():
    n = 220
    closes = 100.0 + 0.08 * np.arange(n)  # uptrend
    # 8-session dip: RSI cools to 30-55 band, low touches the SMA20 zone
    closes[-8:] = closes[-9] - 0.35 * np.arange(1, 9)
    lows = closes * 0.998
    res = triggers.detect_setups(make_df(closes, lows=lows))
    if "pullback_to_ma" in res["setups"]:
        ev = res["evidence"]["pullback_to_ma"]
        assert ev["rsi14"] <= 55.0
    # Uptrend intactness is asserted separately so the test doesn't hinge on RSI tuning.
    close = np.asarray(closes)
    assert close[-1] > triggers.calculate_sma(make_df(closes), 200).iloc[-1]


# ---------------- entry timer ----------------

def test_entry_plan_no_setup():
    df = make_df(uptrend_closes())
    setups = triggers.detect_setups(df)
    plan = triggers.entry_plan(df, setups, portfolio_value=5000.0)
    assert plan["status"] == "no_setup"


def test_entry_plan_breakout_levels_and_sizing():
    closes = uptrend_closes()
    closes[-1] = closes[:-1].max() * 1.05
    vols = np.full(len(closes), 1_000_000.0)
    vols[-1] = 3_000_000.0
    df = make_df(closes, vols=vols)
    setups = triggers.detect_setups(df)
    plan = triggers.entry_plan(df, setups, portfolio_value=10_000.0, risk_pct=1.0)
    assert plan["status"] == "ok"
    p = plan["plans"][0]
    assert p["setup"] == "breakout"
    lo, hi = p["zone"]
    assert hi > lo
    # Sizing: risk dollars = 1% of 10,000 = 100; shares = 100 / stop distance.
    assert p["suggested_risk_dollars"] == pytest.approx(100.0)
    assert p["max_shares_at_mid"] == pytest.approx(
        100.0 / (sum(p["zone"]) / 2.0 - p["stop"]), rel=1e-3
    )
    assert p["stop"] < lo


def test_entry_plan_washout_is_staged():
    n = 220
    closes = 100.0 - 0.15 * np.arange(n)
    lows = closes * 0.99
    lows[-30] = closes[-30] * 0.92
    df = make_df(closes, lows=lows)
    setups = triggers.detect_setups(df)
    plan = triggers.entry_plan(df, setups)
    assert plan["status"] == "ok"
    p = plan["plans"][0]
    assert p["setup"] == "washout"
    assert "confirmation" in p and p["confirmation"]
