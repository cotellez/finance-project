"""Offline tests for the curated ETF comparison universe."""

import numpy as np
import pandas as pd
import pytest

from finance import hunter
from finance.etf_universe import (
    BENCHMARK,
    COMPARISON_WINDOW,
    SECTOR_TO_ETFS,
    SHARPE_RF,
    _sharpe_cagr,
    all_etf_symbols,
    rank_best_etf_per_sector,
)


def make_df(n=250, drift=0.0004, noise=0.01):
    idx = pd.date_range("2025-01-01", periods=n, freq="B")
    rng = np.random.default_rng(7)
    rets = drift + noise * rng.standard_normal(n)
    close = 100.0 * np.cumprod(1.0 + rets)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "adjusted_close": close,
            "volume": np.full(n, 1_000_000.0),
        },
        index=idx,
    )


def test_universe_uses_valid_vanguard_materials_fund():
    assert "VAW" in SECTOR_TO_ETFS["Basic Materials"]
    assert "VMB" not in all_etf_symbols(include_benchmark=True)
    assert BENCHMARK not in all_etf_symbols(include_benchmark=False)
    assert len(all_etf_symbols(include_benchmark=True)) == 35


def test_sharpe_constant_matches_hunter_gate():
    assert SHARPE_RF == hunter.SHARPE_RF
    df = make_df()
    table = _sharpe_cagr(df, COMPARISON_WINDOW)
    gate_sharpe, gate_cagr = hunter.sharpe_and_cagr(df.tail(COMPARISON_WINDOW))
    assert table["sharpe"] == pytest.approx(gate_sharpe)
    assert table["cagr"] == pytest.approx(gate_cagr)


def test_rank_best_etf_uses_the_gate_window():
    frames = {
        "SPY": make_df(drift=0.0002),
        "XLK": make_df(drift=0.0001),
        "VGT": make_df(drift=0.0005),
        "FTEC": make_df(drift=0.0015),
    }
    ranked = rank_best_etf_per_sector(frames)
    tech = [r for r in ranked["rows"] if r["sector"] == "Technology"]
    assert len(tech) == 1
    assert tech[0]["symbol"] == "FTEC"
    best_sharpe = max(
        hunter.sharpe_and_cagr(frames[sym].tail(COMPARISON_WINDOW))[0]
        for sym in ("XLK", "VGT", "FTEC")
    )
    assert tech[0]["sharpe"] == pytest.approx(best_sharpe)
