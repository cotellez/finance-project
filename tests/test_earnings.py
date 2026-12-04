"""Offline tests for the earnings analyst (finance.earnings)."""

import pandas as pd
import pytest

from finance.earnings import MAX_QUARTERS, earnings_report, revision_summary, summarize_surprises


def test_summarize_surprises_beats_and_streak():
    rows = [
        {"quarter": "Q1", "estimate": 1.00, "actual": 1.10},
        {"quarter": "Q2", "estimate": 1.00, "actual": 1.05},
        {"quarter": "Q3", "estimate": 1.00, "actual": 1.20},
    ]
    s = summarize_surprises(rows)
    assert s["quarters"] == 3
    assert s["beats"] == 3
    assert s["misses"] == 0
    assert s["beat_rate"] == 1.0
    assert s["streak"] == 3
    assert s["avg_surprise_pct"] > 0
    assert s["rows"][-1]["surprise_pct"] == pytest.approx(20.0)


def test_summarize_surprises_miss_streak_is_negative():
    rows = [
        {"quarter": "Q1", "estimate": 2.00, "actual": 1.90},
        {"quarter": "Q2", "estimate": 2.00, "actual": 1.80},
    ]
    s = summarize_surprises(rows)
    assert s["streak"] == -2
    assert s["misses"] == 2


def test_summarize_surprises_streak_resets():
    rows = [
        {"quarter": "Q1", "estimate": 1.0, "actual": 1.1},
        {"quarter": "Q2", "estimate": 1.0, "actual": 0.9},
        {"quarter": "Q3", "estimate": 1.0, "actual": 1.05},
    ]
    s = summarize_surprises(rows)
    assert s["streak"] == 1  # only the latest is part of the current streak
    assert s["beats"] == 2 and s["misses"] == 1


def test_summarize_surprises_skips_bad_rows_and_caps():
    rows = [{"quarter": f"Q{i}", "estimate": 1.0, "actual": 1.1} for i in range(12)]
    rows.append({"quarter": "bad", "estimate": None, "actual": 1.2})
    s = summarize_surprises(rows)
    assert s["quarters"] == MAX_QUARTERS


def test_summarize_surprises_requires_valid_rows():
    with pytest.raises(ValueError):
        summarize_surprises([{"quarter": "Q1", "estimate": None, "actual": 1.0}])
    with pytest.raises(ValueError):
        summarize_surprises([])


def test_revision_summary_detects_direction():
    # Real yfinance shape: rows = periods, columns = time drift.
    trend = pd.DataFrame(
        {
            "current": [2.0, 2.4, 8.0],
            "7daysAgo": [1.9, 2.45, 8.2],
            "30daysAgo": [1.85, 2.5, 8.2],
            "60daysAgo": [1.82, 2.55, 8.2],
            "90daysAgo": [1.8, 2.6, 8.1],
            "currency": ["USD"] * 3,
        },
        index=["0q", "+1q", "0y"],
    )
    s = revision_summary(trend)
    by_h = {r["horizon"]: r for r in s["revisions"]}
    assert by_h["0q"]["direction"] == "up"
    assert by_h["+1q"]["direction"] == "down"
    assert by_h["0y"]["direction"] == "down"
    assert s["ups"] == 1 and s["downs"] == 2
    assert s["verdict"] == "mixed"


def test_revision_summary_flat_and_verdicts():
    trend = pd.DataFrame(
        {"current": [2.0, 2.7], "90daysAgo": [2.0, 2.5]},
        index=["0q", "+1q"],
    )
    s = revision_summary(trend)
    by_h = {r["horizon"]: r for r in s["revisions"]}
    assert by_h["0q"]["direction"] == "flat"
    assert s["verdict"] == "upgrades"

    down = pd.DataFrame({"current": [1.0], "90daysAgo": [1.2]}, index=["0q"])
    assert revision_summary(down)["verdict"] == "downgrades"


def test_revision_summary_validates():
    with pytest.raises(ValueError):
        revision_summary(pd.DataFrame())
    with pytest.raises(ValueError):
        revision_summary("nope")
    with pytest.raises(ValueError):
        revision_summary(pd.DataFrame({"bogus": [1.0, 2.0]}, index=["0q", "+1q"]))
    # Missing 90daysAgo drift column
    with pytest.raises(ValueError):
        revision_summary(pd.DataFrame({"current": [1.0, 2.0]}, index=["0q", "+1q"]))


def test_earnings_report_mocks_yfinance(monkeypatch):
    import yfinance as yf

    hist = pd.DataFrame(
        {
            "epsEstimate": [1.0, 1.0],
            "epsActual": [1.1, 1.2],
        },
        index=[pd.Timestamp("2026-03-31"), pd.Timestamp("2026-06-30")],
    )
    trend = pd.DataFrame(
        {"current": [2.0, 2.4], "7daysAgo": [1.9, 2.35], "30daysAgo": [1.85, 2.3], "60daysAgo": [1.8, 2.25], "90daysAgo": [1.8, 2.2]},
        index=["0q", "+1q"],
    )

    class FakeTicker:
        def __init__(self, symbol):
            pass

        @property
        def earnings_history(self):
            return hist

        @property
        def eps_trend(self):
            return trend

    monkeypatch.setattr(yf, "Ticker", FakeTicker)
    monkeypatch.setattr("finance.earnings.fetch_earnings_date", lambda s: "2026-11-17")
    monkeypatch.setattr(
        "finance.earnings.check_earnings_blackout",
        lambda s, d: {"symbol": s, "earnings_date": d, "in_blackout": True},
    )
    report = earnings_report("spy")
    assert report["symbol"] == "SPY"
    assert report["surprises"]["streak"] == 2
    assert report["revisions"]["verdict"] == "upgrades"
    assert report["next_earnings_date"] == "2026-11-17"
    assert report["blackout"]["in_blackout"] is True
