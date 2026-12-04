"""Offline tests for expanded hunt behavior: CLOSE band and frame cache."""

import numpy as np
import pandas as pd
import pytest

from finance import hunter


def frame_for_sharpe(target, n=252, vol=0.01, window=126):
    """Deterministic alternating returns with a target TAIL-window Sharpe.

    ``pct_change().dropna()`` removes the first bar of ``tail(window)``;
    the alternating pattern leaves the remaining returns with a
    ``-vol/(window-1)`` mean bias, so compensate here.
    """
    mean = (target * vol * np.sqrt(252) + hunter.SHARPE_RF) / 252.0 + vol / (window - 1)
    rets = np.array([mean + vol, mean - vol] * (n // 2), dtype=float)[:n]
    close = 100.0 * np.cumprod(1.0 + rets)
    idx = pd.date_range("2025-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "adjusted_close": close,
            "volume": np.full(n, 1_000_000.0),
        },
        index=idx,
    )


def test_close_band_uses_absolute_distance_for_negative_best_sharpe():
    frames = {
        "BEST": frame_for_sharpe(-0.60),
        "NEAR": frame_for_sharpe(-0.65),
        "FAR": frame_for_sharpe(-1.00),
        "SPY": frame_for_sharpe(-2.00),
    }
    fetcher = lambda sym, period=None, interval=None: frames.get(sym)

    near = hunter.etf_sanity_gate("NEAR", ["BEST"], fetcher=fetcher)
    far = hunter.etf_sanity_gate("FAR", ["BEST"], fetcher=fetcher)

    assert near["best_etf_sharpe"] < 0
    assert near["pass"] is False
    assert near["close"] is True
    assert near["close_threshold"] == pytest.approx(-0.69, abs=0.02)
    assert near["distance_from_best"] == pytest.approx(-0.05, abs=0.02)
    assert near["pct_of_best"] is None
    assert far["close"] is False


def test_close_band_still_matches_85pct_for_positive_best_sharpe():
    frames = {
        "BEST": frame_for_sharpe(0.60),
        "NEAR": frame_for_sharpe(0.52),
        "SPY": frame_for_sharpe(0.10),
    }
    fetcher = lambda sym, period=None, interval=None: frames.get(sym)
    near = hunter.etf_sanity_gate("NEAR", ["BEST"], fetcher=fetcher)
    assert near["pass"] is False
    assert near["close"] is True
    assert near["close_threshold"] == pytest.approx(0.51, abs=0.02)


def test_run_hunt_passes_frame_cache_and_does_not_filter_by_top_sectors(monkeypatch):
    seen = {}

    def fake_evaluate(symbol, frame_cache=None):
        seen.setdefault("symbols", []).append(symbol)
        seen["frame_cache"] = frame_cache
        return {"symbol": symbol, "qualified": False, "flag": "test"}

    monkeypatch.setattr(hunter, "evaluate_candidate", fake_evaluate)
    monkeypatch.setattr(
        hunter,
        "rank_sectors",
        lambda: [{"symbol": "XLK", "sector": "Technology", "classification": "Strong Bullish"}],
    )
    monkeypatch.setattr(hunter, "fetch_screen_candidates", lambda size=50: ["AAA", "ZZZ"])
    monkeypatch.setattr(hunter, "load_prune_list", lambda: {"pruned": {}})

    result = hunter.run_hunt(top_n=1)
    assert seen["symbols"] == ["AAA", "ZZZ"]  # ZZZ is outside the top sector
    assert isinstance(seen["frame_cache"], dict)
    assert result["top_sectors"][0]["symbol"] == "XLK"
