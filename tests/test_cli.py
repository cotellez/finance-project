"""Tests for finance CLI."""

import pytest
from finance.cli import add_transaction, get_summary, load_transactions


class _Args:
    """Minimal argparse namespace stand-in."""

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


def test_add_income(tmp_path):
    db = tmp_path / "finance.json"
    tx = add_transaction("income", 1000.0, "Salary", "2026-09-01", db_path=db)
    assert tx["amount"] == 1000.0
    assert tx["type"] == "income"
    assert tx["category"] == "Salary"

    txs = load_transactions(db)
    assert len(txs) == 1


def test_add_expense(tmp_path):
    db = tmp_path / "finance.json"
    add_transaction("income", 500.0, "Freelance", "2026-09-01", db_path=db)
    add_transaction("expense", 50.0, "Groceries", "2026-09-02", db_path=db)

    summary = get_summary(db)
    assert summary["total_income"] == 500.0
    assert summary["total_expense"] == 50.0
    assert summary["balance"] == 450.0
    assert summary["count"] == 2


def test_invalid_amount(tmp_path):
    db = tmp_path / "finance.json"
    with pytest.raises(ValueError):
        add_transaction("income", -10.0, "Bad", db_path=db)
    with pytest.raises(ValueError):
        add_transaction("expense", 0.0, "Zero", db_path=db)


def test_invalid_type(tmp_path):
    db = tmp_path / "finance.json"
    with pytest.raises(ValueError):
        add_transaction("transfer", 100.0, "Invalid", db_path=db)


# --- Sandbox watchlist CLI ---

class _Args:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


def test_watchlist_handlers_roundtrip(tmp_path, monkeypatch, capsys):
    import pandas as pd
    from finance.cli import (
        handle_watchlist_add,
        handle_watchlist_list,
        handle_watchlist_evaluate,
    )
    from finance import watchlist as wl

    def _df(price):
        return pd.DataFrame(
            {
                "open": [price, price, price],
                "high": [price, price, price],
                "low": [price, price, price],
                "close": [price, price, price],
                "adjusted_close": [price, price, price],
                "volume": [0.0, 0.0, 0.0],
            }
        )

    prices = {"AAPL": 100.0, "SPY": 500.0}

    def _fetch(symbol, period="5d"):
        return _df(prices[symbol])

    monkeypatch.setattr(wl, "fetch_daily_with_fallback", _fetch)

    db = tmp_path / "sandbox_predictions.json"

    args = _Args(symbol="AAPL", type="winner", hypothesis="breakout thesis", horizon=30)
    assert handle_watchlist_add(args, db_path=db) == 0

    out = capsys.readouterr().out
    assert "SANDBOX / TRAINING PREDICTION ONLY" in out
    assert "Logged WINNER prediction for AAPL" in out

    assert handle_watchlist_list(_Args(), db_path=db) == 0
    out = capsys.readouterr().out
    assert "AAPL" in out
    assert "SANDBOX / TRAINING PREDICTION ONLY" in out

    prices["AAPL"] = 110.0  # stock up, winner on track
    assert handle_watchlist_evaluate(_Args(), db_path=db) == 0
    out = capsys.readouterr().out
    assert "CORRECT" in out
    assert "SANDBOX / TRAINING PREDICTION ONLY" in out


def test_handle_trials_empty_ledger(monkeypatch, capsys):
    from finance.cli import handle_trials
    from finance import paper_trading as pt

    monkeypatch.setattr(
        pt, "load_ledger", lambda *a, **k: {"cash": 2000.0, "positions": {}, "fills": []}
    )
    assert handle_trials(_Args()) == 0
    out = capsys.readouterr().out
    assert "No feature trials on record" in out


def test_handle_trials_scoreboard(monkeypatch, capsys):
    import pandas as pd
    from finance.cli import handle_trials
    from finance import paper_trading as pt
    from finance import stock_data as sd

    ledger = {
        "cash": 1800.0,
        "positions": {
            "ABC": {
                "shares": 2.0, "avg_price": 50.0,
                "source": "feature_trial", "note": "breakout_retest | stop 47.00",
            }
        },
        "fills": [
            {"ts": "2026-11-11", "action": "BUY", "symbol": "ABC", "price": 50.0,
             "shares": 2.0, "source": "feature_trial", "note": "breakout_retest"},
        ],
    }
    monkeypatch.setattr(pt, "load_ledger", lambda *a, **k: ledger)
    frame = pd.DataFrame(
        {"adjusted_close": [52.5]},
        index=pd.bdate_range("2026-11-11", periods=1),
    )
    monkeypatch.setattr(sd, "fetch_daily", lambda sym, *a, **k: frame)

    assert handle_trials(_Args()) == 0
    out = capsys.readouterr().out
    assert "Feature-trial scoreboard" in out
    assert "OPEN  ABC" in out
    assert "+5.0%" in out  # (52.5/50 - 1) * 100
    assert "BUY fills tagged: 1" in out


def test_handle_entry_paper_stage(monkeypatch, capsys):
    from finance.cli import handle_entry
    from finance import triggers as tg
    from finance import hunter as hu

    plan_card = {
        "setup": "breakout_retest", "action": "limit buy at retest level",
        "zone": [36.09, 36.33], "stop": 34.79,
        "confirmation": "reclaim of level on volume",
        "invalidation": "daily close below 34.79",
    }
    setups = {
        "setups": ["breakout_retest"],
        "evidence": {"breakout_retest": {"breakout_level": 36.21}},
        "metrics": {"close": 36.02, "as_of": "2026-11-11", "rsi14": 55.0, "atr14": 0.47,
                    "sma20": 35.27, "sma50": 34.17, "sma200": 32.23},
        "plan": {"plans": [plan_card]},
    }
    monkeypatch.setattr(tg, "scan_symbol", lambda symbol, **k: {"symbol": symbol, "setups": setups, "plan": {"plans": [plan_card]}})
    captured = {}
    monkeypatch.setattr(
        hu, "stage_for_paper_trade",
        lambda symbol, price, dollars=100.0, db_path=None, source=None, note=None: captured.update(
            {"symbol": symbol, "price": price, "source": source, "note": note}
        ) or {"symbol": symbol, "shares": 2.77, "price": price},
    )

    args = _Args(symbol="SCHD", account=5420.0, risk_pct=1.0, paper_stage=True, dollars=100.0)
    assert handle_entry(args) == 0
    out = capsys.readouterr().out
    assert "tagged feature_trial" in out
    assert captured["source"] == "feature_trial"
    assert captured["symbol"] == "SCHD"
    assert "breakout_retest" in captured["note"]
    assert captured["price"] == 36.02


def test_handle_entry_paper_stage_without_setup_errors(monkeypatch, capsys):
    from finance.cli import handle_entry
    from finance import triggers as tg

    setups = {"setups": [], "evidence": {},
              "metrics": {"close": 100.0, "as_of": "2026-11-11", "rsi14": 45.0, "atr14": 1.0,
                          "sma20": 99.0, "sma50": 98.0, "sma200": 95.0},
              "plan": {"status": "no_setup"}}
    monkeypatch.setattr(tg, "scan_symbol", lambda symbol, **k: {"symbol": symbol, "setups": setups, "plan": setups})
    args = _Args(symbol="JPM", account=None, risk_pct=1.0, paper_stage=True, dollars=100.0)
    rc = handle_entry(args)
    assert rc == 0
    out = capsys.readouterr().out
    assert "No actionable setup" in out
