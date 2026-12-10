"""Tests for finance CLI."""

import argparse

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


# --- Paper exit rails CLI ---

def test_paper_rails_handler_reports_status(monkeypatch, capsys, tmp_path):
    """The paper-rails command prints per-ticket status and manual rails."""
    import json

    from finance import cli as cli_mod

    ledger = tmp_path / "paper_trading.json"
    ledger.write_text(
        json.dumps(
            {
                "cash": 1900.0,
                "positions": {"AAA": {"shares": 1.0, "avg_price": 100.0}},
                "fills": [
                    {
                        "ts": "2026-11-05T02:24:29+00:00",
                        "action": "BUY",
                        "symbol": "AAA",
                        "price": 100.0,
                        "shares": 1.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def fake_evaluate(**kwargs):
        return {
            "cash": 1900.0,
            "positions": [
                {
                    "symbol": "AAA",
                    "shares": 1.0,
                    "avg_price": 100.0,
                    "price": 110.0,
                    "stop": 95.0,
                    "stop_breached": False,
                    "market_value": 110.0,
                    "pnl": 10.0,
                    "pnl_pct": 10.0,
                    "days_held": 7,
                    "fast_veto_reasons": [],
                    "fundamental_veto_reasons": [],
                    "fundamentals_checked": True,
                    "time_box_breached": False,
                    "breaches": [],
                    "status": "HOLD",
                    "manual_rails": ["rail_3_sector_rotation"],
                }
            ],
            "drops": [],
            "time_box": [],
            "holds": ["AAA"],
            "errors": [],
            "manual_rails": {"rail_3_sector_rotation": "Sector Bearish Rotation"},
            "evaluated_at": "2026-11-12T00:00:00+00:00",
        }

    monkeypatch.setattr(cli_mod, "evaluate_paper_book", fake_evaluate, raising=False)
    monkeypatch.setattr(
        "finance.paper_rails.evaluate_paper_book", fake_evaluate, raising=True
    )

    assert cli_mod.handle_paper_rails(_Args()) == 0
    out = capsys.readouterr().out
    assert "Paper Exit Rails" in out
    assert "AAA" in out
    assert "HOLD" in out
    assert "rail_3_sector_rotation" in out


# --- Broader-market screen CLI ---

def test_handle_stock_screen_renders_actionable_and_held(capsys, monkeypatch):
    from finance import cli
    from finance import stock_screener

    canned = {
        "counts": {
            "symbols_requested": 3,
            "priced": 3,
            "scored": 3,
            "presented": 1,
            "held": 1,
            "no_fundamentals": 1,
        },
        "params": {
            "sector": None,
            "purpose": None,
            "limit": 1,
            "hurdle_rate": 4.0,
        },
        "rows": [
            {
                "symbol": "AAA",
                "sector": "Technology",
                "latest_price": 10.0,
                "momentum_3m": 5.0,
                "expected_return_pct": 12.3,
                "composite_score": 9.0,
                "purpose_tags": ["wealth"],
            }
        ],
        "held": [
            {
                "symbol": "BBB",
                "sector": "Technology",
                "latest_price": 20.0,
                "momentum_3m": 1.0,
                "expected_return_pct": None,
                "composite_score": 2.0,
                "purpose_tags": [],
                "actionability": {"reasons": ["no_fundamentals"]},
            }
        ],
        "compliance": "RESEARCH_ONLY",
    }
    monkeypatch.setattr(stock_screener, "screen", lambda **kwargs: canned)
    monkeypatch.setattr(cli, "push_context", lambda *a, **k: None)

    args = _Args(sector=None, purpose=None, limit=1, verbose=True, stage=None)
    assert cli.handle_stock_screen(args) == 0
    out = capsys.readouterr().out
    assert "2Y CAGR" in out
    assert "AAA" in out and "BBB" in out
    assert "no_fundamentals" in out
    assert "RESEARCH_ONLY" in out


def _iter_parsers(parser):
    """Yield ``parser`` and every nested subparser beneath it."""
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                yield from _iter_parsers(subparser)


def test_help_renders_for_every_command():
    """Regression: a bare '%' in an argparse help string crashes --help.

    argparse formats each help string with ``% params``, so any literal
    percent sign must be escaped as '%%'. Rendering the root help used to
    raise ``ValueError: unsupported format character``.
    """
    from finance import cli

    parsers = list(_iter_parsers(cli.build_parser()))
    assert len(parsers) > 1  # subcommands were actually discovered
    for parser in parsers:
        assert parser.format_help().strip()
