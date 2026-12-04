"""Offline tests for the paper exit rails (finance.paper_rails)."""

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from finance.paper_rails import (
    MANUAL_RAILS,
    RAIL_ATR_STOP,
    RAIL_FAST_VETO,
    RAIL_FUNDAMENTAL,
    TIME_BOX_DAYS,
    evaluate_paper_book,
    evaluate_ticket,
)


def make_df(n: int = 260, start: float = 100.0, drift: float = 0.0, vol: float = 0.01, seed: int = 7) -> pd.DataFrame:
    """Synthetic daily frame with a controllable trend."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series(start * np.cumprod(1 + rets), index=idx)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
            "adjusted_close": close,
        },
        index=idx,
    )


def trend_df(n: int = 260, start: float = 100.0, end: float = 140.0) -> pd.DataFrame:
    """Deterministic uptrend that ends AT its high.

    A random-walk frame ends below its running high, which correctly trips the
    ratcheted stop (that is exactly how the PFGC ticket dropped). Frames for
    "no breach" cases must therefore end at their high.
    """
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series(np.linspace(start, end, n), index=idx)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.002,
            "low": close * 0.998,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
            "adjusted_close": close,
        },
        index=idx,
    )


def decline_df(n: int = 260, start: float = 140.0, end: float = 90.0) -> pd.DataFrame:
    """Deterministic downtrend - price ends far below its running high."""
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series(np.linspace(start, end, n), index=idx)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.002,
            "low": close * 0.998,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
            "adjusted_close": close,
        },
        index=idx,
    )


def write_ledger(tmp_path, positions, fills=None, cash=1400.0):
    path = tmp_path / "paper_trading.json"
    path.write_text(
        json.dumps({"cash": cash, "positions": positions, "fills": fills or []}),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# evaluate_ticket
# ---------------------------------------------------------------------------
def test_evaluate_ticket_holds_when_no_rail_breaks():
    df = trend_df()
    row = evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=df, info={"pegRatio": 1.0})
    assert row["status"] == "HOLD"
    assert row["breaches"] == []
    assert row["stop_breached"] is False
    assert row["fast_veto_reasons"] == []
    assert row["fundamental_veto_reasons"] == []


def test_evaluate_ticket_flags_atr_stop_breach():
    # Sharp slide: price far below prior highs -> ratcheted stop above price.
    df = decline_df()
    row = evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=df, info={"pegRatio": 1.0})
    assert row["stop_breached"] is True
    assert RAIL_ATR_STOP in row["breaches"]
    assert row["status"] == "DROP"


def test_evaluate_ticket_flags_fundamental_veto():
    df = trend_df()
    info = {"pegRatio": 9.0, "debtToEquity": 300.0, "profitMargins": -0.1}
    row = evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=df, info=info)
    assert RAIL_FUNDAMENTAL in row["breaches"]
    assert row["status"] == "DROP"
    assert "peg_expensive" in row["fundamental_veto_reasons"]
    assert "debt_trap" in row["fundamental_veto_reasons"]


def test_evaluate_ticket_missing_fundamentals_never_veto():
    df = trend_df()
    row = evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=df, info=None)
    assert row["fundamentals_checked"] is False
    assert row["fundamental_veto_reasons"] == []
    assert row["status"] == "HOLD"


def test_evaluate_ticket_requires_price_data():
    with pytest.raises(ValueError):
        evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=pd.DataFrame())
    with pytest.raises(ValueError):
        evaluate_ticket(
            "AAA", shares=1.0, avg_price=100.0, df=pd.DataFrame({"close": [1.0]})
        )


def test_evaluate_ticket_flags_fast_veto_underperformance():
    # Stock falls ~25% over 6 months while SPY is flat -> >10pp underperform.
    n = 260
    idx = pd.bdate_range("2025-01-01", periods=n)
    close = pd.Series(np.linspace(120, 90, n), index=idx)
    df = pd.DataFrame(
        {
            "open": close,
            "high": close * 1.002,
            "low": close * 0.998,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
            "adjusted_close": close,
        },
        index=idx,
    )
    spy = pd.DataFrame(
        {
            "adjusted_close": pd.Series(np.full(n, 100.0), index=idx),
        },
        index=idx,
    )
    row = evaluate_ticket(
        "AAA", shares=1.0, avg_price=100.0, df=df, benchmark_df=spy, info={"pegRatio": 1.0}
    )
    assert "rs_6m_underperform" in row["fast_veto_reasons"]
    assert RAIL_FAST_VETO in row["breaches"]
    assert row["status"] == "DROP"


def test_evaluate_ticket_time_box_flags_after_90_days():
    df = trend_df()
    opened = datetime.now(timezone.utc) - timedelta(days=TIME_BOX_DAYS + 1)
    row = evaluate_ticket("AAA", shares=1.0, avg_price=100.0, df=df, info={}, opened=opened)
    assert row["time_box_breached"] is True
    assert row["status"] == "TIME_BOX"
    assert row["days_held"] >= TIME_BOX_DAYS


def test_evaluate_ticket_reports_pnl():
    df = make_df(n=260, start=110.0, drift=0.0, vol=0.0)
    row = evaluate_ticket("AAA", shares=2.0, avg_price=100.0, df=df, info={})
    assert row["price"] == pytest.approx(110.0)
    assert row["pnl"] == pytest.approx(20.0)
    assert row["pnl_pct"] == pytest.approx(10.0)


# ---------------------------------------------------------------------------
# evaluate_paper_book
# ---------------------------------------------------------------------------
def test_paper_book_evaluates_every_position(tmp_path):
    ledger = write_ledger(
        tmp_path,
        {
            "AAA": {"shares": 1.0, "avg_price": 100.0},
            "BBB": {"shares": 2.0, "avg_price": 50.0},
        },
        fills=[
            {"ts": "2026-11-05T02:24:29+00:00", "action": "BUY", "symbol": "AAA", "price": 100.0, "shares": 1.0},
            {"ts": "2026-11-05T02:31:01+00:00", "action": "BUY", "symbol": "BBB", "price": 50.0, "shares": 2.0},
        ],
    )
    result = evaluate_paper_book(
        db_path=ledger,
        fetch_df=lambda sym: trend_df(),
        fetch_info=lambda sym: {"pegRatio": 1.0},
    )
    assert len(result["positions"]) == 2
    assert set(result["holds"]) == {"AAA", "BBB"}
    assert result["errors"] == []
    assert result["cash"] == pytest.approx(1400.0)


def test_paper_book_isolates_symbol_errors(tmp_path):
    ledger = write_ledger(
        tmp_path,
        {
            "AAA": {"shares": 1.0, "avg_price": 100.0},
            "BAD": {"shares": 1.0, "avg_price": 10.0},
        },
    )

    def fetch(sym):
        if sym == "BAD":
            raise RuntimeError("down")
        return trend_df()

    result = evaluate_paper_book(
        db_path=ledger, fetch_df=fetch, fetch_info=lambda sym: {"pegRatio": 1.0}
    )
    assert len(result["positions"]) == 1
    assert result["positions"][0]["symbol"] == "AAA"
    assert len(result["errors"]) == 1
    assert result["errors"][0]["symbol"] == "BAD"


def test_paper_book_reports_drops(tmp_path):
    ledger = write_ledger(tmp_path, {"AAA": {"shares": 1.0, "avg_price": 100.0}})
    result = evaluate_paper_book(
        db_path=ledger,
        fetch_df=lambda sym: decline_df(),
        fetch_info=lambda sym: {"pegRatio": 1.0},
    )
    assert result["drops"] == ["AAA"]
    assert result["positions"][0]["status"] == "DROP"


def test_paper_book_lists_manual_rails(tmp_path):
    ledger = write_ledger(tmp_path, {"AAA": {"shares": 1.0, "avg_price": 100.0}})
    result = evaluate_paper_book(
        db_path=ledger,
        fetch_df=lambda sym: trend_df(),
        fetch_info=lambda sym: None,
    )
    assert set(result["manual_rails"].keys()) == set(MANUAL_RAILS.keys())
    assert result["positions"][0]["fundamentals_checked"] is False


def test_paper_book_empty_ledger(tmp_path):
    ledger = write_ledger(tmp_path, {})
    result = evaluate_paper_book(
        db_path=ledger,
        fetch_df=lambda sym: make_df(),
        fetch_info=lambda sym: None,
    )
    assert result["positions"] == []
    assert result["drops"] == []
    assert result["errors"] == []
