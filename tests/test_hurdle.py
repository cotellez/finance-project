"""Offline tests for the hurdle-rate comparison (finance.hurdle)."""

import json
from datetime import date

import pytest

from finance.hurdle import (
    hurdle_report,
    parse_dividends,
    parse_purchase_entries,
    reconcile_symbol,
    render_hurdle_report,
)


def tx(tx_type, amount, category, tx_date):
    return {"type": tx_type, "amount": amount, "category": category, "date": tx_date}


# --- parsing -------------------------------------------------------------


def test_parse_multi_lot_entry():
    entries = parse_purchase_entries(
        [tx("expense", 1509.14, "Bought SCHD: 43 @ 34.30 + 1 @ 34.235", "2026-09-09")]
    )
    assert len(entries) == 1
    entry = entries[0]
    assert entry["symbol"] == "SCHD"
    assert entry["date"] == date(2026, 9, 9)
    assert entry["lots"] == [(43.0, 34.3), (1.0, 34.235)]
    assert entry["cost"] == pytest.approx(1509.135)


def test_parse_entry_without_share_count_derives_shares_from_amount():
    entries = parse_purchase_entries(
        [tx("expense", 685.20, "Bought JPM @ 342.6 (broker fill, limit GTC)", "2026-10-16")]
    )
    assert entries[0]["lots"] == [(2.0, 342.6)]
    assert entries[0]["cost"] == pytest.approx(685.20)


def test_parse_entry_with_trailing_note_keeps_amount_intact():
    entries = parse_purchase_entries(
        [
            tx(
                "expense",
                70.06,
                "Bought SCHD 2 @ 35.03 (08/24-09/01 window; reconciles to broker 115 sh)",
                "2026-09-03",
            )
        ]
    )
    assert entries[0]["lots"] == [(2.0, 35.03)]
    assert entries[0]["cost"] == pytest.approx(70.06)


def test_parse_ignores_non_purchase_rows():
    entries = parse_purchase_entries(
        [
            tx("income", 624.73, "Sold NVDA 3.0022 @ 208.0941 (ATR-stop exit)", "2026-11-03"),
            tx("income", 1000.0, "Cash deposit", "2026-10-16"),
            tx("expense", 0.5, "NVDA reinvest 0.0022 @ 230.8224", "2026-10-01"),
        ]
    )
    assert entries == []


def test_parse_dividends_matches_symbol_and_keyword_only():
    transactions = [
        tx("income", 12.26, "SCHD cash dividend 09/28", "2026-10-01"),
        tx("income", 0.50, "NVDA qual div reinvest 10/01", "2026-10-01"),
        tx("income", 1000.0, "Cash deposit", "2026-10-16"),
    ]
    totals = parse_dividends(transactions, ["SCHD", "JPM"])
    assert totals == {"SCHD": 12.26}


def test_parse_dividends_excludes_unheld_symbols():
    transactions = [tx("income", 0.50, "NVDA qual div reinvest 10/01", "2026-10-01")]
    assert parse_dividends(transactions, ["SCHD"]) == {}


# --- reconciliation ------------------------------------------------------


def test_reconcile_accepts_matching_lots():
    entries = parse_purchase_entries(
        [tx("expense", 685.20, "Bought JPM @ 342.6 (broker fill, limit GTC)", "2026-10-16")]
    )
    ok, reason = reconcile_symbol(
        "JPM", {"symbol": "JPM", "shares": 2.0, "cost_basis": 342.6}, entries
    )
    assert ok, reason


def test_reconcile_rejects_share_mismatch():
    entries = parse_purchase_entries(
        [tx("expense", 685.20, "Bought JPM @ 342.6 (broker fill, limit GTC)", "2026-10-16")]
    )
    ok, reason = reconcile_symbol(
        "JPM", {"symbol": "JPM", "shares": 3.0, "cost_basis": 342.6}, entries
    )
    assert not ok
    assert "3" in reason and "2" in reason


def test_reconcile_rejects_missing_ledger_entries():
    ok, reason = reconcile_symbol(
        "XLP", {"symbol": "XLP", "shares": 7.0, "cost_basis": 92.21}, []
    )
    assert not ok
    assert "no purchase entries" in reason


# --- report math ---------------------------------------------------------


LEDGER = [
    tx("expense", 1000.00, "Bought AAA 10 @ 100.0", "2025-01-01"),
    tx("income", 25.00, "AAA cash dividend Q1", "2025-04-01"),
    tx("income", 1000.00, "Cash deposit", "2025-01-01"),
]


def test_hurdle_dollars_use_compounded_floor_over_holding_period():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 100.0},
        LEDGER,
        4.0,
        as_of=date(2026, 1, 1),
    )
    symbol = report["symbols"][0]
    # 365 days at 4% -> hurdle = cost * 1.04 - cost
    assert symbol["hurdle"] == pytest.approx(1000.0 * (1.04 - 1.0))
    assert symbol["cost"] == pytest.approx(1000.0)
    assert symbol["dividends"] == pytest.approx(25.0)


def test_actual_dollars_include_dividends():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 110.0},
        LEDGER,
        4.0,
        as_of=date(2026, 1, 1),
    )
    symbol = report["symbols"][0]
    assert symbol["pnl"] == pytest.approx(100.0)
    assert symbol["actual"] == pytest.approx(125.0)
    assert symbol["spread"] == pytest.approx(125.0 - symbol["hurdle"])


def test_beat_and_miss_verdicts():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    beat = hurdle_report(positions, {"AAA": 130.0}, LEDGER, 4.0, as_of=date(2026, 1, 1))
    assert beat["book"]["spread"] > 0
    assert beat["book"]["vs_floor_pts"] > 0

    miss = hurdle_report(positions, {"AAA": 99.0}, LEDGER, 4.0, as_of=date(2026, 1, 1))
    assert miss["book"]["spread"] < 0
    assert miss["book"]["vs_floor_pts"] < 0


def test_annualized_rate_is_compounded_from_total_return():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 110.0},
        LEDGER,
        4.0,
        as_of=date(2026, 1, 1),
    )
    book = report["book"]
    assert book["holding_days"] == pytest.approx(365.0)
    expected = ((1.0 + book["total_return_pct"] / 100.0) - 1.0) * 100.0
    assert book["annualized_pct"] == pytest.approx(expected)


def test_unreconciled_symbol_is_excluded_with_warning():
    positions = [{"symbol": "AAA", "shares": 11.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 110.0},
        LEDGER,
        4.0,
        as_of=date(2026, 1, 1),
    )
    assert report["symbols"] == []
    assert any("does not reconcile" in w for w in report["warnings"])


def test_missing_price_excludes_symbol_and_warns():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(positions, {}, LEDGER, 4.0, as_of=date(2026, 1, 1))
    assert report["symbols"] == []
    assert any("no current price" in w for w in report["warnings"])


def test_short_history_is_flagged_provisional():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 110.0},
        LEDGER,
        4.0,
        as_of=date(2025, 4, 1),
    )
    assert report["book"]["provisional"] is True


def test_full_year_is_not_provisional():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions,
        {"AAA": 110.0},
        LEDGER,
        4.0,
        as_of=date(2026, 1, 1),
    )
    assert report["book"]["provisional"] is False


def test_multiple_lots_are_capital_weighted():
    transactions = [
        tx("expense", 900.00, "Bought AAA 9 @ 100.0", "2025-01-01"),
        tx("expense", 100.00, "Bought AAA 1 @ 100.0", "2025-12-31"),
    ]
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 100.0}, transactions, 4.0, as_of=date(2026, 1, 1)
    )
    # 90% of capital held 365 days, 10% held 1 day -> 328.6 days
    assert report["symbols"][0]["holding_days"] == pytest.approx(328.6, abs=0.05)


# --- rendering -----------------------------------------------------------


def test_render_includes_dollar_comparison_and_provisional_note():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 110.0}, LEDGER, 4.0, as_of=date(2025, 4, 1)
    )
    text = render_hurdle_report(report)
    assert "Hurdle Rate vs Cash Floor (4.00%/yr)" in text
    assert "BEAT" in text
    assert "PROVISIONAL" in text
    assert "$" in text


def test_render_shows_miss():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 99.0}, LEDGER, 4.0, as_of=date(2026, 1, 1)
    )
    assert "MISS" in render_hurdle_report(report)


def test_render_reports_warnings():
    positions = [{"symbol": "AAA", "shares": 11.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 110.0}, LEDGER, 4.0, as_of=date(2026, 1, 1)
    )
    text = render_hurdle_report(report)
    assert "Warnings:" in text
    assert "no comparable history" in text.lower()


def test_short_window_annualized_is_suppressed_as_not_meaningful():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 99.0}, LEDGER, 4.0, as_of=date(2025, 3, 31)
    )
    symbol = report["symbols"][0]
    assert symbol["annualized_meaningful"] is False
    text = render_hurdle_report(report)
    assert "n/m" in text
    assert "not meaningful yet" in text


def test_period_rate_is_like_for_like_over_the_same_window():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 110.0}, LEDGER, 4.0, as_of=date(2026, 1, 1)
    )
    book = report["book"]
    # Over 365 days the floor period rate equals the annual rate exactly.
    assert book["period_floor_pct"] == pytest.approx(4.0)
    assert book["period_vs_floor_pts"] == pytest.approx(
        book["total_return_pct"] - 4.0
    )


def test_short_window_period_floor_is_prorated():
    positions = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]
    report = hurdle_report(
        positions, {"AAA": 110.0}, LEDGER, 4.0, as_of=date(2025, 4, 1)
    )
    book = report["book"]
    # 90 days of a 4% annual floor -> ~0.99%, not 4%.
    assert 0.5 < book["period_floor_pct"] < 1.5
    assert book["period_floor_pct"] < 4.0


# --- CLI -----------------------------------------------------------------


class _Args:
    def __init__(self, **kwargs):
        self.rate = kwargs.get("rate")


def _patch_cli(monkeypatch, tmp_path, prices, transactions, hurdle_rate="4.0"):
    from finance import cli as cli_mod

    portfolio = tmp_path / "portfolio.json"
    portfolio.write_text(
        '[{"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}]', encoding="utf-8"
    )
    ledger = tmp_path / "finance.json"
    ledger.write_text(json.dumps(transactions), encoding="utf-8")

    monkeypatch.setattr(cli_mod, "load_portfolio", lambda *a, **k: [
        {"symbol": "AAA", "shares": 10.0, "cost_basis": 100.0}
    ])
    monkeypatch.setattr(cli_mod, "load_transactions", lambda *a, **k: transactions)
    monkeypatch.setattr(cli_mod, "_fetch_current_prices", lambda *a, **k: dict(prices))
    monkeypatch.setattr(
        cli_mod, "recall", lambda key=None, *a, **k: hurdle_rate if key == "hurdle_rate" else None
    )
    return cli_mod


def test_cli_hurdle_command_prints_dollar_comparison(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER)
    assert cli_mod.handle_portfolio_hurdle(_Args()) == 0
    out = capsys.readouterr().out
    assert "Hurdle Rate vs Cash Floor (4.00%/yr)" in out
    assert "AAA" in out
    assert "BEAT" in out


def test_cli_hurdle_command_rate_override(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER, hurdle_rate=None)
    assert cli_mod.handle_portfolio_hurdle(_Args(rate=8.0)) == 0
    out = capsys.readouterr().out
    assert "8.00%/yr" in out


def test_cli_hurdle_command_without_stored_rate_fails_loudly(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER, hurdle_rate=None)
    assert cli_mod.handle_portfolio_hurdle(_Args()) == 1
    err = capsys.readouterr().err
    assert "hurdle rate" in err.lower()
    assert "finance memory remember hurdle_rate" in err


def test_cli_hurdle_command_rejects_invalid_stored_rate(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER, hurdle_rate="abc")
    assert cli_mod.handle_portfolio_hurdle(_Args()) == 1
    assert "not a number" in capsys.readouterr().err


def test_cli_summary_includes_hurdle_block(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER)
    monkeypatch.setattr(cli_mod, "push_context", lambda *a, **k: None)
    assert cli_mod.handle_portfolio_summary(_Args()) == 0
    out = capsys.readouterr().out
    assert "Portfolio Summary" in out
    assert "Hurdle Rate vs Cash Floor" in out


def test_cli_summary_survives_hurdle_failure(monkeypatch, capsys, tmp_path):
    """A broken hurdle block must never take down the valuation summary."""
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(cli_mod, "hurdle_report", boom)
    monkeypatch.setattr(cli_mod, "push_context", lambda *a, **k: None)
    assert cli_mod.handle_portfolio_summary(_Args()) == 0
    captured = capsys.readouterr()
    assert "Portfolio Summary" in captured.out
    assert "Total Cost Basis" in captured.out
    assert "unavailable" in captured.err


def test_cli_summary_notes_missing_rate_without_failing(monkeypatch, capsys, tmp_path):
    cli_mod = _patch_cli(monkeypatch, tmp_path, {"AAA": 110.0}, LEDGER, hurdle_rate=None)
    monkeypatch.setattr(cli_mod, "push_context", lambda *a, **k: None)
    assert cli_mod.handle_portfolio_summary(_Args()) == 0
    out = capsys.readouterr().out
    assert "Portfolio Summary" in out
    assert "Hurdle comparison skipped" in out

