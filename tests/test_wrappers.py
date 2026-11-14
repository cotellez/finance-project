"""Offline tests for the cross-provider wrapper comparison (finance.wrappers)."""

import pandas as pd
import pytest

from finance import wrappers as wrappers_mod
from finance.wrappers import (
    SECTOR_WRAPPERS,
    TOP_HOLDING_CONCENTRATION,
    _sector_key,
    compare_wrappers,
    render_wrapper_report,
)


def make_df(n: int = 300, start: float = 100.0, vol: float = 0.012, seed: int = 11) -> pd.DataFrame:
    """Synthetic daily frame with a controllable volatility level."""
    import numpy as np

    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series(start * np.cumprod(1 + rng.normal(0.0, vol, n)), index=idx)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": pd.Series([1_000_000.0] * n, index=idx),
            "adjusted_close": close,
        },
        index=idx,
    )


def patch_sources(monkeypatch, prices: dict, profiles: dict, holdings: dict):
    """Stub out the three network-backed helpers."""
    monkeypatch.setattr(
        wrappers_mod,
        "_price_and_volatility",
        lambda sym: {
            "price": prices[sym],
            "atr": prices[sym] * 0.02,
            "atr_pct": 2.0,
            "stop_distance_pct": 6.0,
            "as_of": "2026-11-12",
        },
    )
    monkeypatch.setattr(wrappers_mod, "_fund_profile", lambda sym: profiles.get(sym, {}))
    monkeypatch.setattr(wrappers_mod, "_holdings_profile", lambda sym: holdings.get(sym, {}))


# --- sector key resolution ----------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Healthcare", "Healthcare"),
        ("healthcare", "Healthcare"),
        ("health", "Healthcare"),
        ("Consumer Staples", "Consumer Staples"),
        ("staples", "Consumer Staples"),
        ("tech", "Technology"),
        ("discretionary", "Consumer Discretionary"),
        ("re", "Real Estate"),
        ("comm", "Communication Services"),
    ],
)
def test_sector_key_aliases(raw, expected):
    assert _sector_key(raw) == expected


def test_unknown_sector_raises():
    with pytest.raises(ValueError):
        compare_wrappers("Bogus Sector", 1000.0)


def test_nonpositive_deployable_raises():
    with pytest.raises(ValueError):
        compare_wrappers("Healthcare", 0)


# --- capital efficiency (the durable wrapper lever) ----------------------


def test_lower_price_wrapper_strands_less_cash(monkeypatch):
    prices = {"XLV": 188.00, "FHLC": 89.00}
    profiles = {"XLV": {}, "FHLC": {}}
    holdings = {"XLV": {}, "FHLC": {}}
    patch_sources(monkeypatch, prices, profiles, holdings)

    report = compare_wrappers("Healthcare", 722.52)
    rows = {r["symbol"]: r for r in report["wrappers"]}

    # XLV: 3 sh = 564 -> 158 stranded. FHLC: 8 sh = 712 -> 10 stranded.
    assert rows["XLV"]["shares_affordable"] == 3
    assert rows["FHLC"]["shares_affordable"] == 8
    assert rows["FHLC"]["stranded_cash"] < rows["XLV"]["stranded_cash"]
    assert rows["XLV"]["stranded_pct"] > 20.0


def test_wrappers_ranked_by_stranded_cash(monkeypatch):
    patch_sources(
        monkeypatch,
        {"XLV": 188.00, "VHT": 346.00, "FHLC": 89.00},
        {"XLV": {}, "VHT": {}, "FHLC": {}},
        {"XLV": {}, "VHT": {}, "FHLC": {}},
    )
    report = compare_wrappers("Healthcare", 722.52)
    order = [r["symbol"] for r in report["wrappers"]]
    assert order == ["FHLC", "VHT", "XLV"]


def test_heat_per_dollar_is_reported_per_wrapper(monkeypatch):
    patch_sources(
        monkeypatch,
        {"XLV": 188.00, "FHLC": 89.00},
        {"XLV": {}, "FHLC": {}},
        {"XLV": {}, "FHLC": {}},
    )
    report = compare_wrappers("Healthcare", 722.52)
    rows = {r["symbol"]: r for r in report["wrappers"]}
    assert rows["XLV"]["heat_per_1000"] == pytest.approx(60.0)
    assert rows["FHLC"]["heat_per_1000"] == pytest.approx(60.0)


# --- profile fields -------------------------------------------------------


def test_concentration_flag_fires_above_threshold(monkeypatch):
    patch_sources(
        monkeypatch,
        {"XLV": 188.00, "FHLC": 89.00},
        {"XLV": {}, "FHLC": {}},
        {
            "XLV": {"top_holding": "LLY Eli Lilly", "top_holding_pct": 0.169, "n_holdings": 60},
            "FHLC": {"top_holding": "LLY Eli Lilly", "top_holding_pct": 0.146, "n_holdings": 400},
        },
    )
    report = compare_wrappers("Healthcare", 722.52)
    rows = {r["symbol"]: r for r in report["wrappers"]}
    assert rows["XLV"]["concentrated"] is True
    assert rows["FHLC"]["concentrated"] is False
    assert TOP_HOLDING_CONCENTRATION == 0.15


def test_expense_ratio_and_yield_are_carried_through(monkeypatch):
    patch_sources(
        monkeypatch,
        {"XLV": 188.00},
        {"XLV": {"expense_ratio": 0.08, "dividend_yield": 1.38, "bid": 188.0, "ask": 188.1, "avg_volume": 1000.0}},
        {"XLV": {}},
    )
    report = compare_wrappers("Healthcare", 722.52)
    row = report["wrappers"][0]
    assert row["expense_ratio"] == pytest.approx(0.08)
    assert row["dividend_yield"] == pytest.approx(1.38)
    assert row["spread_bp"] is not None
    assert row["spread_bp"] > 0


def test_stale_crossed_quote_yields_no_spread(monkeypatch):
    """A crossed quote (ask < bid) is not a usable spread and must not be reported."""
    patch_sources(
        monkeypatch,
        {"XLV": 188.00},
        {"XLV": {"bid": 188.2, "ask": 188.1}},
        {"XLV": {}},
    )
    report = compare_wrappers("Healthcare", 722.52)
    assert report["wrappers"][0]["spread_bp"] is None


# --- resilience -----------------------------------------------------------


def test_missing_price_excludes_wrapper_and_reports_error(monkeypatch):
    def fake_price(sym):
        if sym == "FHLC":
            raise ValueError("No price data for FHLC")
        return {
            "price": 188.00,
            "atr": 3.76,
            "atr_pct": 2.0,
            "stop_distance_pct": 6.0,
            "as_of": "2026-11-12",
        }

    monkeypatch.setattr(wrappers_mod, "_price_and_volatility", fake_price)
    monkeypatch.setattr(wrappers_mod, "_fund_profile", lambda sym: {})
    monkeypatch.setattr(wrappers_mod, "_holdings_profile", lambda sym: {})

    report = compare_wrappers("Healthcare", 722.52)
    symbols = [r["symbol"] for r in report["wrappers"]]
    assert "FHLC" not in symbols
    assert any("FHLC" in e for e in report["errors"])


def test_holdings_parser_handles_dataframe(monkeypatch):
    """The upstream holdings payload is a DataFrame; the parser must handle it."""
    df = pd.DataFrame(
        {"Name": ["Eli Lilly and Co", "Johnson & Johnson"], "Holding Percent": [0.169, 0.098]},
        index=pd.Index(["LLY", "JNJ"], name="Symbol"),
    )

    class FakeFunds:
        top_holdings = df

    class FakeTicker:
        def __init__(self, sym):
            self.funds_data = FakeFunds()

    import yfinance as yf

    monkeypatch.setattr(yf, "Ticker", FakeTicker)
    out = wrappers_mod._holdings_profile("XLV")
    assert out["top_holding_pct"] == pytest.approx(0.169)
    assert out["n_holdings"] == 2
    assert "LLY" in out["top_holding"]


# --- rendering ------------------------------------------------------------


def test_render_includes_key_columns_and_notes(monkeypatch):
    patch_sources(
        monkeypatch,
        {"XLV": 188.00, "FHLC": 89.00},
        {"XLV": {"expense_ratio": 0.08}, "FHLC": {"expense_ratio": 0.084}},
        {"XLV": {"top_holding": "LLY Eli Lilly", "top_holding_pct": 0.169, "n_holdings": 60}},
    )
    report = compare_wrappers("Healthcare", 722.52)
    text = render_wrapper_report(report)
    assert "Wrapper comparison: Healthcare" in text
    assert "Stranded" in text
    assert "Heat/$1k" in text
    assert "single-name concentration" in text
    assert "Notes:" in text


def test_render_shows_errors(monkeypatch):
    def fake_price(sym):
        raise ValueError("No price data")

    monkeypatch.setattr(wrappers_mod, "_price_and_volatility", fake_price)
    report = compare_wrappers("Healthcare", 722.52)
    text = render_wrapper_report(report)
    assert "Errors:" in text


def test_sector_map_covers_all_rotation_sectors():
    """Every sector the rotation module ranks should have wrapper alternatives."""
    from finance.sector_rotation import SECTOR_ETFS

    for symbol, sector in SECTOR_ETFS.items():
        assert sector in SECTOR_WRAPPERS, f"no wrappers mapped for {sector} ({symbol})"
        assert symbol in SECTOR_WRAPPERS[sector], f"{symbol} missing from {sector} wrappers"
