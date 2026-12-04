"""Offline tests for the broader-market screener (no network calls)."""

import numpy as np
import pandas as pd
import pytest

from finance import stock_screener as ss


def make_df(n=260, start=100.0, end=100.0):
    prices = np.linspace(start, end, n)
    idx = pd.date_range("2025-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {
            "open": prices,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "adjusted_close": prices,
            "volume": np.full(n, 1_000_000.0),
        },
        index=idx,
    )


SAFE_INFO = {
    "sector": "Technology",
    "beta": 0.5,
    "dividendYield": 0.03,
    "trailingPE": 10.0,
}


def _screen(monkeypatch, info, start=100.0, end=110.0):
    monkeypatch.setattr(ss, "universe_symbols", lambda sector=None: ["TST"])
    frames = {"TST": make_df(start=start, end=end)}

    def fetcher(symbol, period=None, interval=None):
        return frames.get(symbol)

    result = ss.screen(
        sector="Technology",
        include_gainers=False,
        hurdle_rate=4.0,
        fetcher=fetcher,
        info_fetcher=lambda sym: info,
    )
    return result, frames["TST"]


def test_hurdle_uses_full_history_cagr_not_six_month_annualization(monkeypatch):
    # First half flat at 100, second half to 103: 6M annualized = 6.09%,
    # but full-history CAGR is only ~2.91% - below the 4% cash floor.
    prices = np.concatenate([np.full(130, 100.0), np.linspace(100.0, 103.0, 130)])
    monkeypatch.setattr(ss, "universe_symbols", lambda sector=None: ["TST"])
    df = make_df(n=len(prices))
    df["adjusted_close"] = prices
    df["close"] = prices

    result = ss.screen(
        sector="Technology",
        include_gainers=False,
        hurdle_rate=4.0,
        fetcher=lambda sym, period=None, interval=None: {"TST": df}.get(sym),
        info_fetcher=lambda sym: SAFE_INFO,
    )
    assert result["rows"] == []
    held = result["held"][0]
    assert held["expected_return_pct"] == pytest.approx(2.91, abs=0.05)
    assert "below_hurdle_4pct" in held["actionability"]["reasons"]


def test_no_fundamentals_stays_visible_in_held(monkeypatch):
    result, _ = _screen(monkeypatch, None)
    assert result["rows"] == []
    assert result["counts"]["no_fundamentals"] == 1
    held = result["held"]
    assert len(held) == 1
    assert held[0]["symbol"] == "TST"
    assert held[0]["actionability"]["reasons"] == ["no_fundamentals"]


def test_sector_mismatch_is_retained_with_a_reason(monkeypatch):
    info = dict(SAFE_INFO, sector="Healthcare")
    result, _ = _screen(monkeypatch, info)
    assert result["rows"] == []
    held = result["held"]
    assert len(held) == 1
    assert held[0]["actionability"]["reasons"] == ["sector_mismatch"]
    assert held[0]["purpose_tags"] == ["value", "safety"]


def test_actionable_row_uses_full_history_number(monkeypatch):
    # 100 -> 110 across the frame: ~9.7% CAGR, clears the hurdle.
    result, _ = _screen(monkeypatch, SAFE_INFO, start=100.0, end=110.0)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["expected_return_pct"] == pytest.approx(9.68, abs=0.05)
    assert result["rows"][0]["actionable"] is True
