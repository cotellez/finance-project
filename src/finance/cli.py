#!/usr/bin/env python3
"""Finance & US Stock Market CLI implementation."""

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path
from finance.jsonstore import (
    PROJECT_ROOT,
    FileLock,
    atomic_write_json,
    resolve_path,
)
from finance.memory import (
    DEFAULT_LONG_TERM_DB,
    DEFAULT_SHORT_TERM_DB,
    remember,
    recall,
    forget,
    push_context,
    clear_short_term_memory,
    get_short_term_memory,
    load_long_term_memory,
)
from finance.stock_data import fetch_daily
from finance.indicators import analyze_market_data
from finance.alerts import add_alert, list_alerts, remove_alert, check_alerts
from finance.insider_tracker import insider_report
from finance.portfolio import (
    load_portfolio,
    add_position,
    calculate_portfolio_metrics,
)
from finance.fred import get_latest_observation
from finance.optimization import optimize_portfolio
from finance.backtest import backtest_sma_crossover
from finance.screener import score_stocks
from finance.reports import generate_market_briefing
from finance.watchlist import load_watchlist, add_prediction, evaluate_watchlist
from finance.tax_lots import load_tax_lots, add_tax_lot, realize_tax_lots
from finance.dividends import analyze_portfolio_dividends
from finance.hurdle import hurdle_report, render_hurdle_report
from finance.wrappers import compare_wrappers, render_wrapper_report
from finance.rebalance import calculate_portfolio_drift, generate_rebalance_orders
from finance.sector_rotation import BENCHMARK, build_sector_report
from finance.pruner import (
    add_prune,
    evaluate_symbol,
    evaluate_universe,
    graduate_prune,
    load_prune_list,
    run_amnesty,
    run_veto_backtest,
)
from finance.hunter import run_hunt, stage_for_paper_trade
from finance.ingest import ingest_file
import pandas as pd

DEFAULT_DB = PROJECT_ROOT / "finance.json"

_VALID_TX_TYPES = ("income", "expense")


def _validate_transaction_list(txs: list, db_path: Path) -> None:
    """Validate the schema of every transaction; raise ValueError on the first bad record."""
    for tx in txs:
        if not isinstance(tx, dict):
            raise ValueError(f"Transaction database '{db_path}' contains a non-object record.")
        if tx.get("type") not in _VALID_TX_TYPES:
            raise ValueError(
                f"Transaction database '{db_path}' contains a record with invalid 'type': {tx.get('type')!r}."
            )
        amount = tx.get("amount")
        if not isinstance(amount, (int, float)) or not math.isfinite(float(amount)):
            raise ValueError(f"Transaction database '{db_path}' contains a record with invalid 'amount': {amount!r}.")
        if float(amount) <= 0:
            raise ValueError(f"Transaction database '{db_path}' contains a record with non-positive 'amount'.")
        if not isinstance(tx.get("category"), str) or not tx["category"].strip():
            raise ValueError(f"Transaction database '{db_path}' contains a record with invalid 'category'.")
        if tx.get("date") is not None and not isinstance(tx["date"], str):
            raise ValueError(f"Transaction database '{db_path}' contains a record with invalid 'date'.")


def load_transactions(db_path: Path | None = None) -> list:
    db_path = resolve_path(db_path, DEFAULT_DB)
    if not db_path.exists():
        return []
    try:
        with open(db_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Transaction database '{db_path}' is corrupted (invalid JSON): {e}") from e
    if not isinstance(data, list):
        raise ValueError(f"Transaction database '{db_path}' must contain a JSON list of transactions.")
    _validate_transaction_list(data, db_path)
    return data


def get_summary(db_path: Path | None = None) -> dict:
    txs = load_transactions(db_path)
    total_income = sum(t["amount"] for t in txs if t["type"] == "income")
    total_expense = sum(t["amount"] for t in txs if t["type"] == "expense")
    balance = total_income - total_expense
    return {
        "total_income": round(total_income, 2),
        "total_expense": round(total_expense, 2),
        "balance": round(balance, 2),
        "count": len(txs),
    }


def add_transaction(tx_type: str, amount: float, category: str, tx_date: str = None, db_path: Path | None = None) -> dict:
    return add_transaction_impl(tx_type, amount, category, tx_date, db_path)


def handle_add(args, db_path: Path | None = None) -> int:
    try:
        tx = add_transaction_impl(
            tx_type=args.type,
            amount=args.amount,
            category=args.category,
            tx_date=args.date,
            db_path=db_path,
        )
        print(f"Added {tx['type']}: ${tx['amount']:.2f} for '{tx['category']}' on {tx['date']}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def add_transaction_impl(tx_type: str, amount: float, category: str, tx_date: str = None, db_path: Path | None = None) -> dict:
    db_path = resolve_path(db_path, DEFAULT_DB)
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise ValueError("Amount must be a number.")
    if not math.isfinite(amount):
        raise ValueError("Amount must be a finite number.")
    if amount <= 0:
        raise ValueError("Amount must be greater than zero.")
    if tx_type not in ("income", "expense"):
        raise ValueError("Type must be either 'income' or 'expense'.")
    if not isinstance(category, str) or not category.strip():
        raise ValueError("Category must be a non-empty string.")

    if not tx_date:
        tx_date = date.today().isoformat()
    else:
        try:
            date.fromisoformat(tx_date)
        except (TypeError, ValueError):
            raise ValueError("Date must be a string in YYYY-MM-DD format.")

    tx = {
        "type": tx_type,
        "amount": round(amount, 2),
        "category": category,
        "date": tx_date,
    }

    with FileLock(db_path):
        txs = load_transactions(db_path)
        txs.append(tx)
        atomic_write_json(
            db_path,
            txs,
            audit=True,
            audit_action="add_transaction",
            audit_detail=f"{tx_type} ${tx['amount']:.2f} '{category}' on {tx_date}",
        )

    push_context(f"Added {tx['type']}: ${tx['amount']:.2f} for '{tx['category']}'")
    return tx


def handle_list(args, db_path: Path | None = None) -> int:
    try:
        txs = load_transactions(db_path)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    push_context("Listed all transactions")
    if not txs:
        print("No transactions recorded yet.")
        return 0
    print(f"{'Date':<12} | {'Type':<8} | {'Amount':<10} | {'Category'}")
    print("-" * 50)
    for t in txs:
        print(f"{t['date']:<12} | {t['type']:<8} | ${t['amount']:<9.2f} | {t['category']}")
    return 0


def handle_summary(args, db_path: Path | None = None) -> int:
    try:
        summary = get_summary(db_path)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    push_context("Viewed financial summary")
    print(f"Total Income:  ${summary['total_income']:.2f}")
    print(f"Total Expense: ${summary['total_expense']:.2f}")
    print(f"Net Balance:   ${summary['balance']:.2f}")
    print(f"Transactions:  {summary['count']}")
    return 0


# Alert CLI handlers
def handle_alert_add(args) -> int:
    try:
        alert = add_alert(args.symbol, args.direction, args.price, note=args.note, expires=args.expires)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    push_context(f"Added {args.direction} alert on {alert['symbol']} @ ${alert['price']:.2f}")
    print(f"Alert #{alert['id']} added: {alert['symbol']} {alert['direction']} ${alert['price']:.2f}")
    if alert.get("note"):
        print(f"Note: {alert['note']}")
    return 0


def handle_alert_list(args) -> int:
    alerts = list_alerts(include_triggered=args.all)
    if not alerts:
        print("No alerts." + ("" if args.all else " (use --all to include triggered)"))
        return 0
    print(f"{'ID':<4} | {'Symbol':<8} | {'Dir':<5} | {'Target':<10} | {'Status':<12} | Note")
    print("-" * 68)
    for a in alerts:
        if a.get("triggered"):
            status = f"TRIGGERED @ {a['triggered_price']:.2f}"
        else:
            status = f"active (exp {a['expires']})" if a.get("expires") else "active"
        print(f"{a['id']:<4} | {a['symbol']:<8} | {a['direction']:<5} | {a['price']:<10.2f} | {status:<12} | {a.get('note', '')}")
    return 0


def handle_alert_check(args) -> int:
    try:
        res = check_alerts()
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    for e in res["errors"]:
        print(f"[error] {e['symbol']} alert #{e['alert_id']}: {e['error']}", file=sys.stderr)
    for x in res["expired"]:
        print(f"expired: #{x['id']} {x['symbol']} {x['direction']} ${x['price']:.2f} (dropped)")
    if res["triggered"]:
        for t in res["triggered"]:
            note = f" ({t['note']})" if t.get("note") else ""
            print(f"TRIGGERED #{t['id']} {t['symbol']} {t['direction']} ${t['price']:.2f} - now ${t['triggered_price']:.2f}{note}")
    else:
        print(f"No triggers. {len(res['still_active'])} alert(s) still active.")
    push_context(f"Checked price alerts: {len(res['triggered'])} triggered")
    return 0


def handle_alert_remove(args) -> int:
    try:
        removed = remove_alert(args.id)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if removed is None:
        print(f"No alert with id {args.id}.")
        return 1
    print(f"Removed alert #{args.id} ({removed['symbol']} {removed['direction']} ${removed['price']:.2f})")
    return 0


def handle_insider(args) -> int:
    report = insider_report(args.symbol, include_congress=not args.no_congress)
    symbol = report["symbol"]
    print(f"=== Insider report: {symbol} ===")
    print("Sources: public disclosures (yfinance + CapitolTrades). Research only - NOT financial advice.")
    insiders = report["insiders"]
    if insiders["status"] == "ok":
        s = insiders["summary"]
        print(
            f"Company insiders: {s.get('rows_returned', 0)} recent rows | "
            f"buys {s.get('buys', 0)} / sells {s.get('sells', 0)} | "
            f"net shares (recent): {s.get('net_shares', 0):+,.0f}"
        )
        for t in insiders["recent"][:10]:
            shares = f"{t['shares']:,.0f}" if t["shares"] is not None else "n/a"
            print(f"  {t['date'][:10]} {t['type']:<14} {shares:>14} {t['insider'][:28]:<28} {t['title'][:24]}")
    else:
        print(f"Company insiders: unavailable ({insiders.get('error', 'no data')})")
    congress = report.get("congress")
    if congress:
        if congress["status"] == "ok":
            c = congress["summary"]
            print(f"Congressional disclosures: {c['count']} recent | buys {c['buys']} / sells {c['sells']}")
            for t in congress["trades"][:10]:
                print(
                    f"  {t['date'][:10]} {t['type']:<12} {t['politician'][:24]:<24} "
                    f"{t['party']:<3} {t['chamber']:<6} {t['amount_range']}"
                )
        else:
            print(f"Congressional disclosures: unavailable - {congress.get('note', '')}")
    push_context(f"Ran insider report for {symbol}")
    return 0


# Exit planner & portfolio risk manager CLI handlers
def handle_exit(args) -> int:
    from finance.exits import exit_plan
    from finance.portfolio import load_portfolio
    from finance.stock_data import fetch_daily

    shares, cost = args.shares, args.cost
    if shares is None or cost is None:
        try:
            pos = next((p for p in load_portfolio() if p["symbol"].upper() == args.symbol.upper()), None)
        except Exception as e:
            print(f"Error loading portfolio: {e}", file=sys.stderr)
            return 1
        if pos is None:
            print(f"Error: {args.symbol} is not in the portfolio; pass --shares and --cost.", file=sys.stderr)
            return 1
        shares, cost = pos["shares"], pos["cost_basis"]
    try:
        df = fetch_daily(args.symbol, period="1y")
        plan = exit_plan(df, shares=shares, cost_basis=cost, atr_multiple=args.atr)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"=== Exit plan: {args.symbol.upper()} ({shares:g} sh @ ${cost:,.2f}) ===")
    print(f"Price {plan['price']:.2f} | P/L ${plan['unrealized_pl']:+,.2f} | state: {plan['state']}")
    print(f"ATR14 {plan['atr14']} | trailing stop {plan['stop']} | open risk ${plan['open_risk_dollars']:,.2f}")
    if plan["stop_breached"]:
        print("  !! Price is BELOW the ratcheted stop - hard invalidation condition is active.")
    if plan["r_multiple"] is not None:
        print(f"Position is at {plan['r_multiple']:.2f}R (risk units locked in so far)")
    print(f"Action: {plan['action']}")
    for r in plan["rules"]:
        print(f"  RULE: {r}")
    push_context(f"Built exit plan for {args.symbol.upper()}")
    return 0


def handle_risk(args) -> int:
    from finance.exits import portfolio_risk
    from finance.portfolio import load_portfolio
    from finance.stock_data import fetch_daily

    try:
        holdings = load_portfolio()
    except Exception as e:
        print(f"Error loading portfolio: {e}", file=sys.stderr)
        return 1
    if not holdings:
        print("Portfolio is empty; nothing to assess.")
        return 0
    frames = {}
    for h in holdings:
        sym = h["symbol"].upper()
        try:
            frames[sym] = fetch_daily(sym, period="1y")
        except Exception as e:
            print(f"Error fetching {sym}: {e}", file=sys.stderr)
            return 1
    try:
        risk = portfolio_risk(holdings, frames)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print("=== Portfolio risk ===")
    print(f"Book value: ${risk['total_value']:,.2f} | as of {risk['as_of'][:10]}")
    for p in risk["positions"]:
        print(
            f"  {p['symbol']:<6} weight {p['weight']*100:5.1f}% | stop {p['stop']:>9.2f} | "
            f"open risk ${p['open_risk_dollars']:>8,.2f} ({p['open_risk_pct']:.2f}%)"
        )
    print(f"Portfolio heat: {risk['portfolio_heat_pct']:.2f}% (cap {risk['heat_cap_pct']:g}%)")
    print(f"95% daily VaR: {risk['var95_daily']*100:.2f}% = ${risk['var95_daily_dollars']:,.2f}")
    for w in risk["warnings"]:
        print(f"  WARN: {w}")
    push_context("Ran portfolio risk assessment")
    return 0


# Earnings analyst CLI handler
def handle_earnings(args) -> int:
    from finance.earnings import earnings_report

    try:
        report = earnings_report(args.symbol)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    s, r = report["surprises"], report["revisions"]
    print(f"=== Earnings analyst: {report['symbol']} ===")
    streak_note = (
        f"{s['streak']:+d} in a row ({'beats' if s['streak'] > 0 else 'misses'})"
        if s["streak"] != 0
        else "no active streak"
    )
    print(
        f"Surprises ({s['quarters']} qtrs): beats {s['beats']} / misses {s['misses']} "
        f"(rate {s['beat_rate']*100:.0f}%) | streak: {streak_note} | avg surprise {s['avg_surprise_pct']*100:+.1f}%"
    )
    for row in s["rows"]:
        pct = f"{row['surprise_pct']:+.1f}%" if row["surprise_pct"] is not None else "n/a"
        print(f"  {row['quarter'][:10]:<12} est {row['estimate']:>8.2f}  act {row['actual']:>8.2f}  {pct:>7}")
    print(f"Revision trend (90d): {r['verdict']} (ups {r['ups']} / downs {r['downs']})")
    for rev in r["revisions"]:
        pct = f"{rev['change_pct']:+.1f}%" if rev["change_pct"] is not None else "n/a"
        print(f"  {rev['horizon']:<8} now {rev['now']:>8.2f}  90d-ago {rev['past_90d']:>8.2f}  {pct:>7} ({rev['direction']})")
    if report["next_earnings_date"]:
        print(f"Next earnings: {report['next_earnings_date']}")
        b = report["blackout"] or {}
        if b.get("in_blackout"):
            print("  Status: IN earnings blackout window (check_earnings_blackout).")
        else:
            print("  Status: outside the 5-day blackout window.")
    else:
        print("Next earnings: unknown")
    print("\nReport only - not advice; blackout gates & risk guardrails still govern real money.")
    push_context(f"Earnings analyst report for {report['symbol']}")
    return 0


# Market CLI handlers
def handle_market_quote(args) -> int:
    try:
        import yfinance as yf
        info = yf.Ticker(args.symbol).info
        if not info or "regularMarketPrice" not in info and "currentPrice" not in info and "previousClose" not in info:
            print(f"No quote found for symbol '{args.symbol}'.")
            return 1

        price = info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose")
        prev_close = info.get("previousClose") or info.get("regularMarketPreviousClose") or 0
        change = price - prev_close if prev_close else None
        change_pct = (change / prev_close * 100) if prev_close and change is not None else None

        print(f"=== Quote: {args.symbol.upper()} ({info.get('shortName') or args.symbol.upper()}) ===")
        print(f"Price:        ${price:.2f}")
        if change is not None:
            pct = f"({change_pct:+.2f}%)" if change_pct is not None else ""
            print(f"Change:       ${change:+.2f} {pct}")
        print(f"Volume:       {info.get('volume', 0):,}")
        if prev_close:
            print(f"Prev Close:   ${prev_close:.2f}")
        push_context(f"Fetched quote for {args.symbol.upper()}")
        return 0
    except Exception as e:
        print(f"Error fetching quote: {e}", file=sys.stderr)
        return 1


def handle_market_analyze(args) -> int:
    try:
        raw_data = fetch_daily(args.symbol)
        df = raw_data
        metrics = analyze_market_data(df)

        print(f"=== Market Analysis: {args.symbol.upper()} ({metrics['date']}) ===")
        print(f"Close Price:          ${metrics['close']:.2f}")
        print(f"Daily Change:         ${metrics['change']:.2f} ({metrics['change_pct']:+.2f}%)")
        print(f"Volume:               {metrics['volume']:,}")
        print(f"20-day SMA:           ${metrics['sma_20'] if metrics['sma_20'] is not None else 'N/A'}")
        print(f"50-day SMA:           ${metrics['sma_50'] if metrics['sma_50'] is not None else 'N/A'}")
        print(f"200-day SMA:          ${metrics['sma_200'] if metrics['sma_200'] is not None else 'N/A'}")
        print(f"14-day RSI:           {metrics['rsi_14'] if metrics['rsi_14'] is not None else 'N/A'} ({metrics['rsi_signal']})")
        print(f"Annualized Volatility: {metrics['volatility_annualized']}%" if metrics['volatility_annualized'] is not None else "Annualized Volatility: N/A")
        if metrics["clv"] is not None:
            clv = metrics["clv"]
            if clv >= 0.8:
                clv_label = "Strong buying pressure (close near high / long lower wick)"
            elif clv <= 0.2:
                clv_label = "Strong selling pressure (close near low / long upper wick)"
            else:
                clv_label = "Balanced session"
            print(f"Close Location Value: {clv:.3f} ({clv_label})")
        print(f"Trend Score:          {metrics['trend']}")
        push_context(f"Analyzed market for {args.symbol.upper()} - Trend: {metrics['trend']}")
        return 0
    except Exception as e:
        print(f"Error analyzing market: {e}", file=sys.stderr)
        return 1


# Portfolio CLI handlers
def handle_portfolio_add(args) -> int:
    try:
        pos = add_position(args.symbol, args.shares, args.cost_basis)
        print(f"Added/Updated position: {pos['symbol']} | {pos['shares']} shares @ ${pos['cost_basis']:.2f}")
        push_context(f"Added portfolio position: {pos['symbol']} ({pos['shares']} shares)")
        return 0
    except Exception as e:
        print(f"Error adding position: {e}", file=sys.stderr)
        return 1


def handle_portfolio_list(args) -> int:
    positions = load_portfolio()
    if not positions:
        print("No portfolio positions recorded yet.")
        return 0

    print(f"{'Symbol':<8} | {'Shares':<10} | {'Cost Basis':<12}")
    print("-" * 38)
    for p in positions:
        print(f"{p['symbol']:<8} | {p['shares']:<10.2f} | ${p['cost_basis']:<11.2f}")
    push_context("Listed portfolio positions")
    return 0


def _fetch_current_prices(positions: list) -> dict:
    """Fetch current prices for held symbols (live quote, daily-close fallback).

    Missing prices are reported and omitted - callers must fail loudly rather
    than value a holding at zero.
    """
    current_prices = {}
    import yfinance as yf

    tickers = yf.Tickers(" ".join(p["symbol"] for p in positions))
    for p in positions:
        sym = p["symbol"]
        info = tickers.tickers[sym].info
        price = info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose")
        if price:
            current_prices[sym] = float(price)
        else:
            # Fallback to latest adjusted daily close if price is missing
            df = fetch_daily(sym)
            if not df.empty:
                current_prices[sym] = float(df.iloc[-1]["adjusted_close"])
            else:
                print(f"Warning: No price data for {sym}, skipping.", file=sys.stderr)
    return current_prices


def _read_hurdle_rate() -> tuple[float | None, str | None]:
    """Read the cash-floor rate from long-term memory.

    Returns (rate, error). The rate is stored as an annual percentage, e.g.
    "4.0" means 4.0%/yr. Set it with:
        finance memory remember hurdle_rate 4.0
    """
    raw = recall("hurdle_rate")
    if raw is None or str(raw).strip() == "":
        return None, (
            "No hurdle rate set. Store the cash floor you want to beat with:\n"
            "    finance memory remember hurdle_rate 4.0"
        )
    try:
        rate = float(str(raw).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None, (
            f"Stored hurdle_rate {raw!r} is not a number. Fix it with:\n"
            "    finance memory remember hurdle_rate 4.0"
        )
    if rate <= 0 or rate > 100:
        return None, (
            f"Stored hurdle_rate {rate:g}% is out of range (0-100). Fix it with:\n"
            "    finance memory remember hurdle_rate 4.0"
        )
    return rate, None


def handle_portfolio_hurdle(args) -> int:
    """Compare portfolio performance against the stored cash floor, in dollars."""
    try:
        positions = load_portfolio()
        if not positions:
            print("No portfolio positions recorded yet.")
            return 0

        rate = getattr(args, "rate", None)
        if rate is None:
            rate, error = _read_hurdle_rate()
            if error:
                print(error, file=sys.stderr)
                return 1
        else:
            rate = float(rate)

        current_prices = _fetch_current_prices(positions)
        transactions = load_transactions()
        report = hurdle_report(positions, current_prices, transactions, rate)
        print(render_hurdle_report(report))
        return 0
    except Exception as e:
        print(f"Error calculating hurdle comparison: {e}", file=sys.stderr)
        return 1


def handle_wrappers(args) -> int:
    """Compare ETF wrappers for one sector across providers."""
    try:
        deployable = float(getattr(args, "deployable", 0) or 0)
        if deployable <= 0:
            # Default to the cash actually available: settled cash plus the
            # market value of the (single-stock) position most likely to be
            # exited. Callers can pass --deployable explicitly.
            from finance.portfolio import load_portfolio

            positions = load_portfolio()
            cash = get_summary().get("balance", 0.0)
            deployable = cash
            if positions:
                deployable += sum(
                    float(p["shares"]) * float(p["cost_basis"]) for p in positions
                )
        report = compare_wrappers(args.sector, deployable)
        print(render_wrapper_report(report))
        push_context(f"Compared {report['sector']} ETF wrappers")
        return 0
    except Exception as e:
        print(f"Error comparing wrappers: {e}", file=sys.stderr)
        return 1


def handle_portfolio_summary(args) -> int:
    try:
        positions = load_portfolio()
        if not positions:
            print("No portfolio positions recorded yet.")
            return 0

        # Fetch current prices for all held symbols
        current_prices = _fetch_current_prices(positions)

        metrics = calculate_portfolio_metrics(positions, current_prices)

        print(f"=== Portfolio Summary ===")
        print(f"Total Cost Basis:  ${metrics['total_cost']:,.2f}")
        print(f"Total Market Val:  ${metrics['total_value']:,.2f}")
        print(f"Total Unrealized P&L: ${metrics['total_pnl']:,.2f} ({metrics['total_pnl_pct']:+.2f}%)")
        print("\nPositions:")
        print(f"{'Symbol':<8} | {'Shares':<8} | {'Basis':<10} | {'Price':<10} | {'Value':<10} | {'P&L':<10}")
        print("-" * 68)
        for item in metrics["positions"]:
            print(f"{item['symbol']:<8} | {item['shares']:<8.2f} | ${item['cost_basis']:<9.2f} | ${item['current_price']:<9.2f} | ${item['current_value']:<9.2f} | ${item['pnl']:<9.2f} ({item['pnl_pct']:+.2f}%)")

        # Hurdle-rate block: isolated so a failure here never degrades the
        # valuation summary above.
        try:
            rate, error = _read_hurdle_rate()
            if error:
                print(f"\n[Hurdle comparison skipped: {error.splitlines()[0]}]")
            else:
                transactions = load_transactions()
                report = hurdle_report(positions, current_prices, transactions, rate)
                print(render_hurdle_report(report))
        except Exception as e:
            print(f"\n[Hurdle comparison unavailable: {e}]", file=sys.stderr)

        push_context("Viewed portfolio valuation summary")
        return 0
    except Exception as e:
        print(f"Error calculating portfolio summary: {e}", file=sys.stderr)
        return 1


def handle_portfolio_analyze(args) -> int:
    try:
        import yfinance as yf

        positions = load_portfolio()
        if not positions:
            print("No portfolio positions recorded yet.")
            return 0

        symbols = [p["symbol"] for p in positions]

        # Fetch current price + key metrics from yfinance in one batch
        tickers = yf.Tickers(" ".join(symbols))
        price_data = {}
        for sym in symbols:
            try:
                info = tickers.tickers[sym].info
                price_data[sym] = {
                    "price": info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose"),
                    "beta": info.get("beta") or info.get("beta3Year"),
                    "dividend_yield": info.get("dividendYield") or info.get("yield") or 0,
                    "expense_ratio": info.get("netExpenseRatio"),
                    "fifty_two_week_low": info.get("fiftyTwoWeekLow"),
                    "fifty_two_week_high": info.get("fiftyTwoWeekHigh"),
                    "ytd_return": info.get("ytdReturn"),
                    "name": info.get("shortName") or info.get("longName") or sym,
                }
            except Exception:
                price_data[sym] = {"price": None, "beta": None, "dividend_yield": 0, "expense_ratio": None, "fifty_two_week_low": None, "fifty_two_week_high": None, "ytd_return": None, "name": sym}

        # Build position rows
        total_cost = 0.0
        total_value = 0.0
        weighted_beta = 0.0
        weighted_div_yield = 0.0
        rows = []

        for p in positions:
            sym = p["symbol"]
            shares = p["shares"]
            basis = p["cost_basis"]
            cost = shares * basis
            total_cost += cost

            pd_info = price_data.get(sym, {})
            price = pd_info.get("price")
            if price is None:
                print(f"Warning: No price data for {sym}, skipping.", file=sys.stderr)
                continue

            val = shares * price
            total_value += val
            pnl = val - cost
            pnl_pct = (pnl / cost) * 100 if cost > 0 else 0.0
            weight = 0.0  # computed after total_value known

            beta = pd_info.get("beta")
            div_yield = pd_info.get("dividend_yield", 0) or 0

            rows.append({
                "symbol": sym,
                "name": pd_info.get("name", sym),
                "shares": shares,
                "cost_basis": basis,
                "price": price,
                "value": val,
                "cost": cost,
                "pnl": pnl,
                "pnl_pct": pnl_pct,
                "beta": beta,
                "dividend_yield": div_yield,
                "expense_ratio": pd_info.get("expense_ratio"),
                "fifty_two_week_low": pd_info.get("fifty_two_week_low"),
                "fifty_two_week_high": pd_info.get("fifty_two_week_high"),
                "ytd_return": pd_info.get("ytd_return"),
            })

        if total_value == 0:
            print("No valid price data for any holdings.")
            return 1

        total_pnl = total_value - total_cost
        total_pnl_pct = (total_pnl / total_cost) * 100 if total_cost > 0 else 0.0

        # Compute weights and weighted metrics
        for r in rows:
            r["weight"] = (r["value"] / total_value) * 100
            weighted_beta += (r["weight"] / 100) * (r["beta"] or 1.0)
            weighted_div_yield += (r["weight"] / 100) * r["dividend_yield"]

        # Display
        print("=" * 70)
        print("  PORTFOLIO ANALYSIS")
        print("=" * 70)
        print()
        print(f"  {'Symbol':<8} {'Shares':>7} {'Cost':>10} {'Price':>10} {'Value':>10} {'P&L':>12} {'P&L%':>8} {'Weight':>7}")
        print("  " + "-" * 78)
        for r in rows:
            pnl_sign = "+" if r["pnl"] >= 0 else ""
            print(f"  {r['symbol']:<8} {r['shares']:>7.2f} {r['cost']:>10.2f} {r['price']:>10.2f} {r['value']:>10.2f} {pnl_sign}{r['pnl']:>10.2f} {r['pnl_pct']:>+7.2f}% {r['weight']:>6.1f}%")
        print("  " + "-" * 78)
        pnl_sign = "+" if total_pnl >= 0 else ""
        print(f"  {'TOTAL':<8} {'':>7} {total_cost:>10.2f} {'':>10} {total_value:>10.2f} {pnl_sign}{total_pnl:>10.2f} {total_pnl_pct:>+7.2f}% {'100.0':>6}%")
        print()

        # Per-position detail cards
        print("=" * 70)
        print("  POSITION DETAILS")
        print("=" * 70)
        for r in rows:
            print()
            print(f"  {r['symbol']} — {r['name']}")
            print(f"  {'Beta:':<16} {r['beta'] if r['beta'] is not None else 'N/A'}")
            print(f"  {'Dividend Yield:':<16} {r['dividend_yield']*100:.2f}%" if r['dividend_yield'] else f"  {'Dividend Yield:':<16} 0.00%")
            if r['expense_ratio'] is not None:
                print(f"  {'Expense Ratio:':<16} {r['expense_ratio']:.2f}%")
            if r['fifty_two_week_low'] and r['fifty_two_week_high']:
                print(f"  {'52-Wk Range:':<16} ${r['fifty_two_week_low']:.2f} – ${r['fifty_two_week_high']:.2f}")
            if r['ytd_return'] is not None:
                print(f"  {'YTD Return:':<16} {r['ytd_return']:+.2f}%")
            print(f"  {'Weight:':<16} {r['weight']:.1f}%")
        print()

        # Portfolio-level summary
        print("=" * 70)
        print("  PORTFOLIO SUMMARY")
        print("=" * 70)
        print(f"  Total Cost Basis:    ${total_cost:,.2f}")
        print(f"  Total Market Value:  ${total_value:,.2f}")
        print(f"  Total Unrealized P&L: {pnl_sign}${abs(total_pnl):,.2f} ({total_pnl_pct:+.2f}%)")
        print(f"  Holdings:            {len(rows)}")
        print(f"  Portfolio Beta:      {weighted_beta:.3f}")
        print(f"  Blended Div Yield:   {weighted_div_yield*100:.2f}%")
        print()

        push_context(f"Analyzed portfolio: {len(rows)} positions, value ${total_value:,.2f}, P&L {total_pnl_pct:+.2f}%")
        return 0
    except Exception as e:
        print(f"Error analyzing portfolio: {e}", file=sys.stderr)
        return 1


def handle_portfolio_tax_lots(args) -> int:
    try:
        lots = load_tax_lots()
        if getattr(args, "symbol", None):
            lots = [l for l in lots if l["symbol"].upper() == args.symbol.upper()]
        if not lots:
            print("No open tax lots recorded.")
            return 0
        print(f"{'Symbol':<8} | {'Shares':<10} | {'Purchase Price':<15} | {'Date':<12} | {'Fees':<6}")
        print("-" * 60)
        for l in lots:
            print(f"{l['symbol']:<8} | {l['shares']:<10.4f} | ${l['purchase_price']:<14.2f} | {l['purchase_date']:<12} | ${l.get('fees', 0.0):.2f}")
        push_context("Listed portfolio tax lots")
        return 0
    except Exception as e:
        print(f"Error listing tax lots: {e}", file=sys.stderr)
        return 1


def handle_portfolio_tax_lot_add(args) -> int:
    try:
        lot = add_tax_lot(
            symbol=args.symbol,
            shares=args.shares,
            purchase_price=args.price,
            purchase_date=args.date,
            fees=args.fees or 0.0,
        )
        print(f"Recorded tax lot: {lot['symbol']} | {lot['shares']} sh @ ${lot['purchase_price']:.2f} on {lot['purchase_date']}")
        push_context(f"Recorded tax lot for {lot['symbol']}")
        return 0
    except Exception as e:
        print(f"Error recording tax lot: {e}", file=sys.stderr)
        return 1


def handle_portfolio_realize(args) -> int:
    try:
        res = realize_tax_lots(
            symbol=args.symbol,
            shares_sold=args.shares,
            sale_price=args.price,
            sale_date=args.date,
            method=args.method.upper(),
        )
        print("=== Realized Tax Lots & Capital Gains ===")
        print(f"Symbol:             {res['symbol']}")
        print(f"Shares Sold:        {res['shares_sold']}")
        print(f"Sale Price:         ${res['sale_price']:.2f}")
        print(f"Method:             {res['method']}")
        print(f"Total Proceeds:     ${res['total_proceeds']:,.2f}")
        print(f"Total Cost Basis:   ${res['total_cost_basis']:,.2f}")
        gain_sign = "+" if res['realized_gain_loss'] >= 0 else ""
        print(f"Realized Gain/Loss: {gain_sign}${res['realized_gain_loss']:,.2f}")
        print("\nAffected Lots:")
        for lot in res["lots_affected"]:
            l_sign = "+" if lot['gain_loss'] >= 0 else ""
            print(f"  {lot['shares_realized']} sh from {lot['purchase_date']} @ ${lot['purchase_price']:.2f} -> {l_sign}${lot['gain_loss']:.2f}")
        push_context(f"Realized {res['shares_sold']} shares of {res['symbol']} ({res['method']})")
        return 0
    except Exception as e:
        print(f"Error realizing tax lots: {e}", file=sys.stderr)
        return 1


def handle_portfolio_dividends(args) -> int:
    try:
        data = analyze_portfolio_dividends()
        if not data["holdings"]:
            print("No portfolio positions recorded yet.")
            return 0
        print("=" * 80)
        print("  PORTFOLIO DIVIDEND & CASH FLOW SCHEDULE")
        print("=" * 80)
        print(f"  {'Symbol':<8} {'Shares':>8} {'Rate':>8} {'Annual Inc':>12} {'Cost Yld':>10} {'Cur Yld':>10} {'Ex-Date':<12}")
        print("  " + "-" * 74)
        for h in data["holdings"]:
            print(f"  {h['symbol']:<8} {h['shares']:>8.2f} ${h['dividend_rate']:>7.2f} ${h['annual_income']:>11.2f} {h['yield_on_cost']:>9.2f}% {h['current_yield']:>9.2f}% {h['ex_dividend_date']:<12}")
        print("  " + "-" * 74)
        print(f"  {'TOTAL':<8} {'':>8} {'':>8} ${data['total_annual_income']:>11.2f} {data['portfolio_yield_on_cost']:>9.2f}% {data['portfolio_current_yield']:>9.2f}%")
        print()
        print(f"  Projected Annual Income:  ${data['total_annual_income']:,.2f}")
        print(f"  Estimated Monthly Cash:   ${data['monthly_estimated_income']:,.2f}")
        print(f"  Portfolio Yield on Cost:   {data['portfolio_yield_on_cost']:.2f}%")
        print(f"  Portfolio Current Yield:   {data['portfolio_current_yield']:.2f}%")
        push_context("Analyzed portfolio dividend cash flows")
        return 0
    except Exception as e:
        print(f"Error analyzing dividends: {e}", file=sys.stderr)
        return 1


def handle_portfolio_drift(args) -> int:
    try:
        positions = load_portfolio()
        if not positions:
            print("No portfolio positions recorded yet.")
            return 0
        target_weights = {}
        for item in args.targets:
            if "=" not in item:
                raise ValueError(f"Target '{item}' must be in format SYMBOL=WEIGHT (e.g., SCHD=0.50)")
            sym, w = item.split("=", 1)
            target_weights[sym.upper().strip()] = float(w)
        
        drifts = calculate_portfolio_drift(positions, target_weights)
        print("=" * 70)
        print("  PORTFOLIO ALLOCATION DRIFT")
        print("=" * 70)
        print(f"  {'Symbol':<8} {'Current Val':>12} {'Current %':>10} {'Target %':>10} {'Drift %':>10}")
        print("  " + "-" * 56)
        for d in drifts:
            drift_sign = "+" if d['drift_pct'] >= 0 else ""
            print(f"  {d['symbol']:<8} ${d['current_value']:>11.2f} {d['current_weight']:>9.2f}% {d['target_weight']:>9.2f}% {drift_sign}{d['drift_pct']:>9.2f}%")
        push_context("Analyzed portfolio allocation drift")
        return 0
    except Exception as e:
        print(f"Error computing drift: {e}", file=sys.stderr)
        return 1


def handle_portfolio_rebalance(args) -> int:
    try:
        positions = load_portfolio()
        if not positions:
            print("No portfolio positions recorded yet.")
            return 0
        target_weights = {}
        for item in args.targets:
            if "=" not in item:
                raise ValueError(f"Target '{item}' must be in format SYMBOL=WEIGHT (e.g., SCHD=0.50)")
            sym, w = item.split("=", 1)
            target_weights[sym.upper().strip()] = float(w)

        res = generate_rebalance_orders(
            positions=positions,
            target_weights=target_weights,
            available_cash=args.cash or 0.0,
            max_position_pct=args.max_single or 25.0,
            max_etf_position_pct=args.max_etf or 90.0,
        )

        print("=" * 75)
        print("  PORTFOLIO REBALANCE ORDERS (GUARDRAIL ENFORCED)")
        print("=" * 75)
        print(f"  Projected Portfolio Value: ${res['projected_portfolio_value']:,.2f}")
        print(f"  Available Cash:            ${res['available_cash']:,.2f}")
        if res["warnings"]:
            print("\n  Guardrail Warnings / Adjustments:")
            for w in res["warnings"]:
                print(f"   * {w}")
        
        if not res["orders"]:
            print("\n  Portfolio is already balanced within tolerances. No trades required.")
            return 0

        print(f"\n  {'Action':<8} {'Symbol':<8} {'Shares':>8} {'Est Price':>12} {'Est Notional':>14} {'Target %':>10}")
        print("  " + "-" * 66)
        for o in res["orders"]:
            print(f"  {o['action']:<8} {o['symbol']:<8} {o['shares']:>8} ${o['estimated_price']:>11.2f} ${o['estimated_notional']:>13.2f} {o['target_weight_pct']:>9.2f}%")
        push_context("Generated portfolio rebalance orders")
        return 0
    except Exception as e:
        print(f"Error generating rebalance orders: {e}", file=sys.stderr)
        return 1


# Macro CLI handlers
def handle_macro_overview(args) -> int:
    indicators = [
        ("FEDFUNDS", "Federal Funds Rate"),
        ("DGS10", "10-Year Treasury Yield"),
        ("CPIAUCSL", "Consumer Price Index (Inflation)"),
        ("UNRATE", "Unemployment Rate"),
    ]
    print("=== US Macroeconomic Dashboard (FRED) ===")
    print(f"{'Indicator':<35} | {'Series ID':<10} | {'Latest Date':<12} | {'Value':<10} | {'Change'}")
    print("-" * 80)
    for series_id, name in indicators:
        try:
            obs = get_latest_observation(series_id)
            change_str = f"{obs['change']:+.2f}" if obs['change'] is not None else "N/A"
            print(f"{name:<35} | {series_id:<10} | {obs['date']:<12} | {obs['value']:<10.2f} | {change_str}")
        except Exception as e:
            print(f"{name:<35} | {series_id:<10} | Error: {e}")
    push_context("Viewed macroeconomic overview dashboard")
    return 0


def handle_macro_series(args) -> int:
    try:
        obs = get_latest_observation(args.series_id)
        print(f"=== FRED Series: {obs['series_id']} ===")
        print(f"Latest Date:   {obs['date']}")
        print(f"Value:         {obs['value']}")
        if obs['previous_value'] is not None:
            print(f"Previous Date: {obs['previous_date']}")
            print(f"Previous Val:  {obs['previous_value']}")
            print(f"Change:        {obs['change']:+.2f}")
        push_context(f"Queried FRED series {obs['series_id']}")
        return 0
    except Exception as e:
        print(f"Error querying FRED series: {e}", file=sys.stderr)
        return 1


def handle_portfolio_optimize(args) -> int:
    try:
        positions = load_portfolio()
        if not positions:
            print("No portfolio positions found to optimize. Add some positions first using 'finance portfolio add'.")
            return 1
        
        tickers = [p["symbol"] for p in positions]
        print(f"Fetching historical data for optimization: {tickers}...")
        price_dict = {}
        for sym in tickers:
            df = fetch_daily(sym)
            price_dict[sym] = df["adjusted_close"]

        price_matrix = pd.DataFrame(price_dict)
        opt = optimize_portfolio(price_matrix, risk_free_rate=args.rf)

        print("=== MPT Portfolio Optimization (Max Sharpe Ratio) ===")
        print(f"Expected Annual Return: {opt['expected_return']:.2f}%")
        print(f"Annualized Volatility:  {opt['volatility']:.2f}%")
        print(f"Sharpe Ratio:           {opt['sharpe_ratio']:.2f}")
        print("\nOptimal Asset Allocation Weights:")
        for t, w in opt["weights"].items():
            print(f"  {t}: {w * 100:.2f}%")

        push_context("Calculated optimal portfolio weights")
        return 0
    except Exception as e:
        print(f"Error optimizing portfolio: {e}", file=sys.stderr)
        return 1


def handle_strategy_backtest(args) -> int:
    try:
        print(f"Running SMA Crossover backtest for {args.symbol.upper()} ({args.fast}/{args.slow})...")
        df = fetch_daily(args.symbol)
        res = backtest_sma_crossover(df, fast_window=args.fast, slow_window=args.slow)

        print(f"=== Backtest Results: {args.symbol.upper()} ===")
        print(f"Strategy Return:     {res['total_strategy_return_pct']:+.2f}%")
        print(f"Buy & Hold Return:   {res['total_market_return_pct']:+.2f}%")
        print(f"Outperformance:      {res['outperformance_pct']:+.2f}%")
        print(f"Max Drawdown:        {res['max_drawdown_pct']:.2f}%")
        print(f"Sharpe Ratio:        {res['sharpe_ratio']:.2f}")

        push_context(f"Backtested {args.symbol.upper()} SMA crossover ({args.fast}/{args.slow})")
        return 0
    except Exception as e:
        print(f"Error running backtest: {e}", file=sys.stderr)
        return 1


def _stage_screened_candidate(symbol: str, args) -> int:
    """Compliance hook: stage a screened name into paper trading (rule: paper first).

    Enforces the 25% single-stock concentration cap against current
    holdings value BEFORE staging, so the screener can never become a
    back door around the guardrails. Staging is paper-only - real capital
    moves through the regular portfolio workflow.
    """
    from finance.risk_guardrails import validate_position_size

    symbol = symbol.upper().strip()
    dollars = float(getattr(args, "dollars", 100.0) or 100.0)
    if dollars <= 0:
        print("--dollars must be positive.", file=sys.stderr)
        return 1

    # Portfolio value for the cap check: holdings market value only
    # (cash is excluded, which is the conservative direction for caps).
    try:
        positions = load_portfolio()
        prices = _fetch_current_prices(positions) if positions else {}
        total = sum(
            float(p.get("shares") or 0.0) * float(prices.get(str(p.get("symbol", "")).upper()) or 0.0)
            for p in positions
        )
    except Exception as e:  # noqa: BLE001 - fail loud, never stage blind
        print(f"Cannot verify concentration cap ({e}); not staging.", file=sys.stderr)
        return 1
    if total <= 0:
        print("No valued holdings; cannot verify 25% cap. Not staging.", file=sys.stderr)
        return 1

    allowed = validate_position_size(dollars, total, max_position_pct=25.0)
    if allowed <= 0:
        print(
            f"Cap check: ${dollars:.2f} would breach the 25% single-stock cap "
            f"(portfolio ${total:,.2f}). Not staging.",
            file=sys.stderr,
        )
        return 1
    if allowed < dollars:
        print(
            f"Cap check: ${dollars:.2f} exceeds 25% of ${total:,.2f}; "
            f"clamping to ${allowed:.2f}."
        )
        dollars = allowed

    try:
        df = fetch_daily(symbol)
        if df is None or df.empty:
            print(f"No price data for {symbol}; not staging.", file=sys.stderr)
            return 1
        price = float(df["adjusted_close"].iloc[-1])
        result = stage_for_paper_trade(
            symbol,
            price,
            dollars=dollars,
            source="screen",
            note="staged from finance screen (paper-first gate)",
        )
    except Exception as e:
        print(f"Staging failed: {e}", file=sys.stderr)
        return 1

    print(
        f"STAGED (paper): {symbol} @ ${price:.2f} x {dollars:.2f} = "
        f"{result.get('shares', round(dollars / price, 4))} shares"
    )
    print("Paper first - promote to real capital only after it proves out.")
    return 0


def handle_stock_screen(args) -> int:
    """Broader-market screener: sector/purpose filters + actionability split."""
    try:
        from finance.stock_screener import screen

        sector = getattr(args, "sector", None)
        purpose = getattr(args, "purpose", None)
        limit = int(getattr(args, "limit", 10) or 10)
        verbose = bool(getattr(args, "verbose", False))

        result = screen(sector=sector, purpose=purpose, limit=limit)
        counts = result["counts"]
        params = result["params"]

        print("=== Broader-Market Stock Screener (momentum + GARP + purpose) ===")
        scope = params["sector"] or "all sectors"
        print(
            f"Scope: {scope} | universe {counts['symbols_requested']} | "
            f"priced {counts['priced']} | scored {counts['scored']}"
        )
        print(
            f"Actionable {counts['presented']} | held {counts['held']} | "
            f"hurdle {params['hurdle_rate']:g}%/yr"
            + (f" | purpose={params['purpose']}" if params["purpose"] else "")
        )
        print()

        def _line(item, rank):
            tags = ",".join(item.get("purpose_tags") or []) or "-"
            cagr = item.get("expected_return_pct")
            cagr_txt = f"{cagr:+.1f}%" if cagr is not None else "n/a"
            return (
                f"{rank:<4} {item['symbol']:<7} {str(item.get('sector') or '-'):<22} "
                f"${item['latest_price']:<9.2f} 3M {item['momentum_3m']:+7.2f}% "
                f"2Y CAGR {cagr_txt:>8} score {item['composite_score']:>7.1f} [{tags}]"
            )

        rows = result["rows"]
        if rows:
            print("--- ACTIONABLE (purpose-tagged AND clears the hurdle) ---")
            for i, item in enumerate(rows, 1):
                print(_line(item, i))
        else:
            print("No actionable candidates this run.")

        held = result["held"]
        if held and verbose:
            print(f"--- HELD (retained, not presented; {len(held)}) ---")
            for item in held:
                reasons = (
                    ",".join(item.get("actionability", {}).get("reasons") or [])
                    or "unspecified"
                )
                print(_line(item, "-") + f"  held: {reasons}")
        elif held:
            print(
                f"({len(held)} candidate(s) held - not actionable; "
                "rerun with --verbose to inspect)"
            )

        if counts.get("no_fundamentals"):
            print(
                f"({counts['no_fundamentals']} symbol(s) held: no fundamentals; "
                "use --verbose)"
            )
        print()
        print(result["compliance"])

        stage = getattr(args, "stage", None)
        if stage:
            return _stage_screened_candidate(stage, args)

        push_context("Ran broader-market stock screener")
        return 0
    except Exception as e:
        print(f"Error running screener: {e}", file=sys.stderr)
        return 1


def handle_report_generate(args) -> int:
    try:
        print("Generating comprehensive market briefing report...")
        report = generate_market_briefing()

        print("\n=== AUTOMATED MARKET BRIEFING REPORT ===")
        print("\n--- 1. Macroeconomic Overview (FRED) ---")
        for k, v in report["macro_indicators"].items():
            if "error" not in v:
                print(f"  {k}: {v['value']} (Date: {v['date']}, Change: {v['change']})")

        print("\n--- 2. Market Tickers Analysis ---")
        for sym, m in report["market_analysis"].items():
            if "error" not in m:
                print(f"  {sym}: Close=${m['close']} | Trend={m['trend']} | RSI={m['rsi_14']} ({m['rsi_signal']})")

        if report["portfolio_summary"]:
            ps = report["portfolio_summary"]
            print("\n--- 3. Portfolio Performance ---")
            print(f"  Total Cost: ${ps['total_cost']:,.2f} | Value: ${ps['total_value']:,.2f} | P&L: ${ps['total_pnl']:,.2f} ({ps['total_pnl_pct']:+.2f}%)")

        if report["portfolio_optimization"]:
            opt = report["portfolio_optimization"]
            print("\n--- 4. Optimal Allocation Weights (MPT) ---")
            print(f"  Expected Return: {opt['expected_return']:.2f}% | Volatility: {opt['volatility']:.2f}% | Sharpe: {opt['sharpe_ratio']:.2f}")
            for t, w in opt["weights"].items():
                print(f"    {t}: {w * 100:.2f}%")

        # News & Sentiment section
        msent = report.get("market_sentiment")
        tsentiments = report.get("ticker_sentiments", [])
        catalysts = report.get("catalysts")

        print("\n--- 5. News & Sentiment ---")
        if msent and "error" not in msent:
            print(f"  Broad Market (RSS): score={msent.get('score', 0.0):+.3f} | label={msent.get('label', 'neutral')} | items={msent.get('items_scored', 0)}")
        elif msent and "error" in msent:
            print(f"  Broad Market (RSS): unavailable ({msent.get('error', 'unknown')})")
        else:
            print("  Broad Market (RSS): not loaded")

        if tsentiments:
            print("  Per-Ticker Sentiment:")
            for ts in tsentiments:
                score_str = f"{ts.get('score', 0.0):+.3f}" if ts.get("score") is not None else "N/A"
                print(f"    {ts['symbol']}: score={score_str} | label={ts.get('label', 'neutral')} | items={ts.get('items', 0)}")

        if catalysts:
            print("  Catalysts Detected:")
            for group, items in catalysts.items():
                if items:
                    titles = [it.get("title", "")[:60] for it in items[:3]]
                    print(f"    {group.upper()} ({len(items)}): {'; '.join(titles)}")

        push_context("Generated automated market briefing report with sentiment")
        return 0
    except Exception as e:
        print(f"Error generating report: {e}", file=sys.stderr)
        return 1


def handle_news_fetch(args) -> int:
    try:
        from finance.newsfeed import fetch_financial_news, score_news_feed, detect_catalysts

        sources = tuple(args.source or ()) or ("cnbc", "marketwatch", "yahoo", "investing")
        feed = fetch_financial_news(sources=sources, limit=args.limit)
        items = feed["items"]

        print(f"=== Financial News Feed ({'+'.join(sources)}) ===")
        print(f"Status: {feed['status'].upper()} | Headlines: {len(items)}")

        if not args.no_sentiment and items:
            score = score_news_feed(items)
            print(f"Aggregate Sentiment: {score['score']:+.3f} ({score['label']}) | Items: {score['items_scored']}")

        if not args.no_catalysts and items:
            catalysts = detect_catalysts(items)
            active = {k: v for k, v in catalysts.items() if v}
            if active:
                print("\nCatalysts Detected:")
                for group, group_items in active.items():
                    titles = [it.get("title", "")[:70] for it in group_items[:3]]
                    print(f"  {group.upper()} ({len(group_items)}): {'; '.join(titles)}")

        if not items:
            print("No news items returned. Feeds may be unavailable (see per-source errors below).")
            for s in feed["sources"]:
                if not s["ok"]:
                    print(f"  FAILED {s['source']}/{s['url']}: {s['error']}")
            return 0

        for s in feed["sources"]:
            if not s["ok"]:
                print(f"  (degraded {s['source']}: {s['error']})")

        print("\nHeadlines:")
        for i, it in enumerate(items, 1):
            src = it.get("source", "?")
            title = it.get("title", "")
            summary = it.get("summary", "")
            print(f"  {i:>2}. [{src}] {title}")
            if summary and len(summary) > 2:
                print(f"       > {summary[:140]}")
            if args.links and it.get("link"):
                print(f"       <{it['link']}>")

        push_context(f"Fetched financial news feed: {len(items)} headlines, status {feed['status']}")
        return 0
    except Exception as e:
        print(f"Error fetching news: {e}", file=sys.stderr)
        return 1


def handle_wrap_up(args) -> int:
    from datetime import datetime

    # 1. Transaction & Budget Review
    # Fail loudly on a corrupt/unreadable ledger rather than wrap up with a
    # fabricated balance that gets archived as if it were real.
    try:
        txs = load_transactions()
    except ValueError as e:
        print("=" * 60)
        print("           FINANCE SESSION WRAP-UP -- ABORTED")
        print("=" * 60)
        print(f"Error reading transaction database: {e}", file=sys.stderr)
        print("No files were modified. Short-term memory left intact for diagnosis.", file=sys.stderr)
        return 1

    total_income = sum(t["amount"] for t in txs if t["type"] == "income")
    total_expense = sum(t["amount"] for t in txs if t["type"] == "expense")
    balance = total_income - total_expense

    print("=" * 60)
    print("           FINANCE SESSION WRAP-UP")
    print("=" * 60)
    print(f"\n--- 1. Transaction Summary ---")
    print(f"  Total Income:   ${total_income:,.2f}")
    print(f"  Total Expenses: ${total_expense:,.2f}")
    print(f"  Net Balance:    ${balance:,.2f}")
    print(f"  Transactions:   {len(txs)}")

    # 2. Portfolio Check
    try:
        positions = load_portfolio()
    except ValueError as e:
        print(f"  Warning: portfolio.json unreadable: {e}", file=sys.stderr)
        positions = []
    portfolio_val = None
    if positions:
        print(f"\n--- 2. Portfolio Holdings ---")
        print(f"  {'Symbol':<8} | {'Shares':<10} | {'Cost Basis':<12}")
        print("  " + "-" * 38)
        total_cost = 0.0
        for p in positions:
            cost = p["shares"] * p["cost_basis"]
            total_cost += cost
            print(f"  {p['symbol']:<8} | {p['shares']:<10.2f} | ${p['cost_basis']:<11.2f}")
        print(f"\n  Total Cost Basis: ${total_cost:,.2f}")
        portfolio_val = total_cost
    else:
        print(f"\n--- 2. Portfolio Holdings ---")
        print("  No positions tracked.")

    # 3. Dynamic "What's Next" Roadmap
    print(f"\n--- 3. What's Next ---")
    roadmap = []
    if len(txs) == 0:
        roadmap.append("  [ ] Record your first transaction: finance add income <amount> <category>")
    if not positions:
        roadmap.append("  [ ] Add your first stock position: finance portfolio add SPY 10 400.00")
    if positions:
        roadmap.append("  [ ] Optimize your portfolio allocation: finance optimize")
    roadmap.append("  [ ] Screen for top momentum stocks: finance screen")
    roadmap.append("  [ ] Check macroeconomic conditions: finance macro overview")
    roadmap.append("  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50")
    roadmap.append("  [ ] Generate a full market briefing: finance report")
    if not roadmap:
        roadmap.append("  All tasks complete. Great session!")

    for item in roadmap:
        print(item)

    # 4. Update progress.md
    progress_path = Path("progress.md")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    progress_entry = f"""
## Session Wrap-Up ({now})
- **Transactions:** {len(txs)} recorded | Net Balance: ${balance:,.2f}
- **Portfolio:** {len(positions)} position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
"""
    for item in roadmap:
        progress_entry += f"  {item.strip()}\n"

    try:
        with FileLock(progress_path):
            if progress_path.exists():
                with open(progress_path, "a", encoding="utf-8") as f:
                    f.write(progress_entry)
            else:
                with open(progress_path, "w", encoding="utf-8") as f:
                    f.write("# Progress Log\n" + progress_entry)
    except Exception as e:
        print(f"  Warning: Could not update progress.md: {e}")

    # 5. Memory archival & clear
    push_context(f"Session wrapped up on {now} | Balance: ${balance:,.2f} | Positions: {len(positions)}")
    clear_short_term_memory()

    print(f"\n--- 4. Session Status ---")
    print(f"  Session wrapped up at {now}")
    print(f"  Short-term memory cleared.")
    print(f"  progress.md updated.")
    print("=" * 60)
    return 0


# Memory CLI handlers
def handle_memory_show(args) -> int:
    long_mem = load_long_term_memory()
    short_mem = get_short_term_memory()
    print("=== Long-Term Memory (Persistent Goals, Rules & Preferences) ===")
    if not long_mem:
        print("  (No long-term memories stored. Use 'finance memory remember <key> <value>')")
    else:
        for k, v in long_mem.items():
            print(f"  {k}: {v}")

    print("\n=== Short-Term Memory (Recent Session Context) ===")
    if not short_mem:
        print("  (Short-term memory is empty)")
    else:
        for i, item in enumerate(short_mem, 1):
            print(f"  {i}. {item}")
    return 0


def handle_memory_remember(args) -> int:
    remember(args.key, args.value)
    print(f"Remembered in long-term memory: {args.key} = {args.value}")
    push_context(f"Stored long-term memory: '{args.key}'")
    return 0


def handle_memory_recall(args) -> int:
    if args.key:
        val = recall(args.key)
        if val is not None:
            print(f"{args.key}: {val}")
        else:
            print(f"Key '{args.key}' not found in long-term memory.")
    else:
        mem = recall()
        if not mem:
            print("Long-term memory is empty.")
        else:
            for k, v in mem.items():
                print(f"{k}: {v}")
    return 0


def handle_memory_forget(args) -> int:
    success = forget(args.key)
    if success:
        print(f"Forgot '{args.key}' from long-term memory.")
        push_context(f"Forgot long-term memory: '{args.key}'")
    else:
        print(f"Key '{args.key}' not found in long-term memory.")
    return 0


def handle_memory_push(args) -> int:
    push_context(args.item)
    print(f"Pushed to short-term memory: {args.item}")
    return 0


def handle_memory_clear(args) -> int:
    clear_short_term_memory()
    print("Cleared short-term memory.")
    return 0


WATCHLIST_BANNER = (
    "================================================================================\n"
    "[SANDBOX / TRAINING PREDICTION ONLY — NOT FINANCIAL ADVICE OR PORTFOLIO ACTION]\n"
    "================================================================================"
)


def handle_watchlist_add(args, db_path: Path | None = None) -> int:
    print(WATCHLIST_BANNER)
    try:
        pred = add_prediction(
            symbol=args.symbol,
            pred_type=args.type,
            hypothesis=args.hypothesis,
            horizon_days=args.horizon,
            db_path=db_path,
        )
        print(f"Logged {pred['type'].upper()} prediction for {pred['symbol']}:")
        print(f"  Hypothesis:    {pred['hypothesis']}")
        print(f"  Initial Price: ${pred['initial_price']:.2f}")
        if pred.get("initial_spy_price"):
            print(f"  SPY Benchmark: ${pred['initial_spy_price']:.2f}")
        print(f"  Horizon:       {pred['horizon_days']} days")
        print(f"  Status:        {pred['status']}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def handle_watchlist_list(args, db_path: Path | None = None) -> int:
    print(WATCHLIST_BANNER)
    try:
        items = load_watchlist(db_path)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not items:
        print("No sandbox predictions recorded yet. Use 'finance watchlist add <SYM> <winner|loser> <HYPOTHESIS>' to start.")
        return 0

    print(f"{'Symbol':<8} | {'Type':<8} | {'Initial $':<10} | {'Horizon':<10} | {'Status':<8} | {'Hypothesis'}")
    print("-" * 80)
    for p in items:
        print(f"{p['symbol']:<8} | {p['type'].upper():<8} | ${p['initial_price']:<9.2f} | {str(p.get('horizon_days', 30)) + 'd':<10} | {p.get('status', 'active'):<8} | {p['hypothesis']}")
    return 0


def handle_watchlist_evaluate(args, db_path: Path | None = None) -> int:
    print(WATCHLIST_BANNER)
    try:
        results = evaluate_watchlist(db_path)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not results:
        print("No sandbox predictions to evaluate.")
        return 0

    print(f"{'Symbol':<7} | {'Type':<6} | {'Init $':<8} | {'Curr $':<8} | {'Stock %':<8} | {'SPY %':<7} | {'Rel %':<7} | {'Result':<7} | {'Status'}")
    print("-" * 80)
    for r in results:
        res_str = "CORRECT" if r["is_correct"] else "WRONG"
        stock_chg = f"{r['price_change_pct']:+.2f}%"
        spy_chg = f"{r['spy_change_pct']:+.2f}%"
        rel_chg = f"{r['relative_return_pct']:+.2f}%"
        print(f"{r['symbol']:<7} | {r['type'].upper():<6} | ${r['initial_price']:<7.2f} | ${r['current_price']:<7.2f} | {stock_chg:<8} | {spy_chg:<7} | {rel_chg:<7} | {res_str:<7} | {r['status']}")

    total = len(results)
    correct_count = sum(1 for r in results if r["is_correct"])
    win_rate = (correct_count / total) * 100 if total > 0 else 0.0
    print("-" * 80)
    print(f"Sandbox Accuracy: {correct_count}/{total} ({win_rate:.1f}%) on track")
    return 0


def handle_sector_rotation(args) -> int:
    try:
        report = build_sector_report()
    except Exception as e:
        print(f"Error building sector report: {e}", file=sys.stderr)
        return 1

    regime = report["macro_regime"]
    print("=== Macro Regime ===")
    print(f"Regime: {regime.get('regime')}")
    details = regime.get("details") or {}
    if "yield_curve_2s10s" in details:
        yc = details["yield_curve_2s10s"]
        print(f"2s10s spread: {yc['value']:.2f}% ({yc.get('date')})")
    if "rate_tone" in details:
        print(f"10Y tone: {details['rate_tone']} | Risk: {details.get('risk_tone')}")
    if regime.get("note"):
        print(f"Note: {regime['note']}")

    print()
    print("=== Sector Rotation (vs SPY) ===")
    header = (
        f"{'#':<3} {'ETF':<6} {'Sector':<26} {'RS 1M':>8} {'RS 3M':>8} "
        f"{'RS 6M':>8} {'Composite':>10} {'Classification':<20}"
    )
    print(header)
    print("-" * len(header))

    def _fmt_pct(v):
        return f"{v * 100:+.1f}%" if v is not None else "n/a"

    for row in report["sectors"]:
        rs = row["rs"]
        print(
            f"{row['rank']:<3} {row['symbol']:<6} {row['sector']:<26} "
            f"{_fmt_pct(rs.get('rs_1m')):>8} {_fmt_pct(rs.get('rs_3m')):>8} "
            f"{_fmt_pct(rs.get('rs_6m')):>8} {_fmt_pct(row['rs_composite']):>10} "
            f"{row['classification']:<20}"
        )

    top = report["sectors"][0] if report["sectors"] else None
    if top:
        push_context(
            f"Sector rotation: top {top['symbol']} ({top['classification']}), "
            f"macro {regime.get('regime')}"
        )
    return 0


def handle_prune_evaluate(args) -> int:
    symbols = [s.upper().strip() for s in args.symbols if s.strip()]
    if not symbols:
        print("No symbols provided.", file=sys.stderr)
        return 1
    try:
        if len(symbols) > 1:
            result = evaluate_universe(symbols, record=args.record)
            rows = result["results"]
        else:
            benchmark_df = fetch_daily(BENCHMARK, period="2y")
            row = evaluate_symbol(symbols[0], benchmark_df=benchmark_df)
            if args.record and row["pruned"]:
                add_prune(
                    row["symbol"], row["fast_reasons"] + row["slow_reasons"]
                )
            rows = [row]
    except Exception as e:
        print(f"Error evaluating symbols: {e}", file=sys.stderr)
        return 1

    pruned_count = 0
    for row in rows:
        reasons = row["fast_reasons"] + row["slow_reasons"]
        status = "PRUNED" if row["pruned"] else "clear"
        flag = f" [{row['flag']}]" if row.get("flag") else ""
        reason_str = f" -> {', '.join(reasons)}" if reasons else ""
        print(f"{row['symbol']:<8} {status:<7}{reason_str}{flag}")
        if row["pruned"]:
            pruned_count += 1
            if args.record and len(symbols) == 1:
                print(f"         recorded to prune list (tier: {row['tier']})")
    if args.record and len(symbols) > 1:
        print(f"Recorded {pruned_count} vetoed symbol(s) to prune list.")
    push_context(f"Prune evaluation: {pruned_count} of {len(rows)} vetoed")
    return 0


def handle_prune_list(args) -> int:
    try:
        data = load_prune_list()
    except Exception as e:
        print(f"Error loading prune list: {e}", file=sys.stderr)
        return 1
    pruned = data.get("pruned", {})
    if not pruned:
        print("Prune list is empty - no mathematically vetoed symbols.")
        return 0
    header = f"{'Symbol':<8} {'Tier':<6} {'Pruned At':<20} {'Reasons'}"
    print(header)
    print("-" * len(header))
    for symbol, entry in sorted(pruned.items()):
        pruned_at = str(entry.get("pruned_at", "?"))[:19]
        print(
            f"{symbol:<8} {entry.get('tier', '?'):<6} {pruned_at:<20} "
            f"{', '.join(entry.get('reasons', []))}"
        )
    push_context(f"Prune list: {len(pruned)} symbol(s)")
    return 0


def handle_prune_audit(args) -> int:
    try:
        result = run_amnesty(mode=args.mode)
    except Exception as e:
        print(f"Error running amnesty audit: {e}", file=sys.stderr)
        return 1
    print(f"=== Prune Amnesty ({result['mode']}) ===")
    print(f"Reviewed: {result['reviewed']}")
    cleared = ", ".join(result["cleared"]) or "none"
    print(f"Cleared (graduated): {len(result['cleared'])} -> {cleared}")
    print(f"Still pruned: {len(result['still_pruned'])}")
    for item in result["still_pruned"]:
        note = f" [{item['note']}]" if item.get("note") else ""
        print(f"  {item['symbol']}: {', '.join(item['reasons'])}{note}")
    if result["errors"]:
        print(f"Errors: {len(result['errors'])}")
        for err in result["errors"]:
            print(f"  {err['symbol']}: {err['error']}")
    push_context(
        f"Prune amnesty {args.mode}: cleared {len(result['cleared'])}, "
        f"still pruned {len(result['still_pruned'])}"
    )
    return 0


def handle_prune_graduate(args) -> int:
    try:
        removed = graduate_prune(args.symbol, note=args.note)
    except Exception as e:
        print(f"Error graduating symbol: {e}", file=sys.stderr)
        return 1
    if removed:
        symbol = args.symbol.upper().strip()
        print(f"Graduated {symbol} from prune list - eligible for research again.")
        push_context(f"Prune amnesty: {symbol} graduated")
        return 0
    print(f"{args.symbol.upper().strip()} is not on the prune list.")
    return 0


def handle_prune_backtest(args) -> int:
    try:
        result = run_veto_backtest(symbols=args.symbols or None)
    except Exception as e:
        print(f"Error running veto backtest: {e}", file=sys.stderr)
        return 1
    print("=== Fast-Veto Backtest (false-negative audit) ===")
    print(
        f"Period: {result['period']} | warmup={result['warmup']} "
        f"forward={result['forward']} step={result['step']}"
    )
    avg_fn = result["avg_false_negative_rate"]
    print(f"Avg false-negative rate (vetoed but beat SPY): {avg_fn}")
    for r in result["per_symbol"]:
        if "error" in r:
            print(f"  {r['symbol']}: error - {r['error']}")
        else:
            print(
                f"  {r['symbol']:<6} obs={r['observations']:<4} "
                f"veto_rate={r['veto_rate']} fn_rate={r['false_negative_rate']}"
            )
    for r in result["per_symbol"]:
        if r.get("survivorship_note"):
            print(f"Note: {r['survivorship_note']}")
            break
    push_context(f"Veto backtest: avg false-negative rate {avg_fn}")
    return 0


def handle_paper_rails(args) -> int:
    """Audit open paper tickets against the automated exit rails (ep#38)."""
    from finance.paper_rails import evaluate_paper_book

    def fetch_info(sym):
        try:
            from finance.pruner import fetch_ticker_info

            return fetch_ticker_info(sym)
        except Exception:  # noqa: BLE001 - fundamentals are optional
            return None

    try:
        result = evaluate_paper_book(fetch_info=fetch_info)
    except Exception as e:
        print(f"Error evaluating paper rails: {e}", file=sys.stderr)
        return 1

    print("=== Paper Exit Rails (paper book only - no real money) ===")
    if not result["positions"] and not result["errors"]:
        print("No open paper positions.")
        return 0
    for p in result["positions"]:
        flags = []
        if p["stop_breached"]:
            flags.append(f"ATR stop breached (stop {p['stop']:.2f})")
        if p["fast_veto_reasons"]:
            flags.append("fast veto: " + ", ".join(p["fast_veto_reasons"]))
        if p["fundamental_veto_reasons"]:
            flags.append("fundamental: " + ", ".join(p["fundamental_veto_reasons"]))
        held = f"{p['days_held']}d" if p["days_held"] is not None else "n/a"
        print(
            f"  {p['symbol']:<6} {p['status']:<9} entry {p['avg_price']:>8.2f} "
            f"now {p['price']:>8.2f} | P/L {p['pnl']:>+8.2f} ({p['pnl_pct']:>+6.2f}%) "
            f"| held {held:>6}"
        )
        for flag in flags:
            print(f"      -> {flag}")
        if not p["fundamentals_checked"]:
            print("      (fundamentals not evaluated)")
    if result["drops"]:
        print(f"DROP (rail breached): {', '.join(result['drops'])}")
    if result["time_box"]:
        print(f"TIME BOX ({90}d): {', '.join(result['time_box'])} - renew or close")
    print(f"HOLD: {', '.join(result['holds']) or 'none'}")
    print("Manual rails (not judged here):")
    for rail, desc in result["manual_rails"].items():
        print(f"  {rail}: {desc}")
    if result["errors"]:
        print(f"Errors: {len(result['errors'])}")
        for err in result["errors"]:
            print(f"  {err['symbol']}: {err['error']}")
    push_context(
        f"Paper rails audit: {len(result['drops'])} drop, "
        f"{len(result['holds'])} hold, {len(result['errors'])} errors"
    )
    return 0


def handle_hunt(args) -> int:
    try:
        result = run_hunt(top_n=args.top_sectors, size=args.size)
    except Exception as e:
        print(f"Error running dark-horse hunt: {e}", file=sys.stderr)
        return 1

    print("=== Dark-Horse Hunt ===")
    sectors = ", ".join(
        f"{s['symbol']} ({s['classification']})" for s in result["top_sectors"]
    )
    print(f"Top sectors (context only - all sectors screened): {sectors}")
    print(
        f"Candidates screened: {result['candidates_screened']} "
        f"(after prune filter: {result['candidates_after_prune_filter']})"
    )
    print(f"Qualified: {len(result['qualified'])}")

    def _pct(value) -> str:
        return f"{value:.1%}" if value is not None else "n/a"

    for c in result["qualified"]:
        gate = c["etf_gate"]
        garp = c["garp"]
        print(
            f"  {c['symbol']:<6} signals={','.join(c['signals'])} "
            f"sector={c['sector']} etf={c['etf']}"
        )
        print(
            f"         sharpe {gate['symbol_sharpe']} vs {gate['best_etf_sharpe']} "
            f"({gate['best_etf']}) | "
            f"6M ann. {_pct(gate.get('symbol_cagr'))} vs {_pct(gate.get('best_etf_cagr'))} | "
            f"PEG {garp['peg_ratio']}"
        )
    print(f"Rejected: {result['rejected_count']}")
    print(f"Next: {result['next_action']}")

    if args.stage_paper:
        if not result["qualified"]:
            print("No qualified candidates to stage.")
        else:
            top = result["qualified"][0]
            price = top["momentum"]["close"]
            try:
                ledger = stage_for_paper_trade(top["symbol"], price, dollars=args.dollars)
                shares = ledger.get("shares", "?") if isinstance(ledger, dict) else "?"
                print(
                    f"Staged {top['symbol']} in paper trading: {shares} sh "
                    f"@ ${price:.2f} (${args.dollars:.0f} budget)"
                )
            except Exception as e:
                print(f"Paper staging failed: {e}", file=sys.stderr)
                return 1
    push_context(
        f"Hunt: {len(result['qualified'])} qualified from "
        f"{result['candidates_screened']} screened"
    )
    return 0


def handle_market_forecast(args) -> int:
    try:
        report = build_sector_report()
        prune_data = load_prune_list()
        hunt = None if args.no_hunt else run_hunt()
    except Exception as e:
        print(f"Error building market forecast: {e}", file=sys.stderr)
        return 1

    print("=== MARKET FORECAST ===")
    regime = report["macro_regime"]
    details = regime.get("details") or {}
    risk = f" ({details.get('risk_tone')})" if details.get("risk_tone") else ""
    print(f"Macro: {regime.get('regime')}{risk}")
    top_sectors = report["sectors"]
    leaders = ", ".join(
        f"{r['symbol']} ({r['classification']})" for r in top_sectors[:4]
    )
    print(f"Sector leaders: {leaders}")
    laggards = [r for r in top_sectors if r["classification"] == "Bearish Rotation"]
    laggard_str = ", ".join(r["symbol"] for r in laggards) or "none"
    print(f"Bearish rotation: {laggard_str}")

    pruned = prune_data.get("pruned", {})
    pruned_str = f" - {', '.join(sorted(pruned))}" if pruned else ""
    print(f"Pruned (hard veto): {len(pruned)} symbols{pruned_str}")

    if hunt:
        print(f"Dark-horse qualified: {len(hunt['qualified'])}")
        for c in hunt["qualified"][:3]:
            print(
                f"  {c['symbol']} ({c['sector']}) signals={','.join(c['signals'])}"
            )

    leader = top_sectors[0]["symbol"] if top_sectors else "n/a"
    push_context(f"Market forecast: macro {regime.get('regime')}, top sector {leader}")
    return 0


def handle_ingest(args) -> int:
    try:
        result = ingest_file(args.path)
    except Exception as e:
        print(f"Ingest failed: {e}", file=sys.stderr)
        return 1
    print(f"Ingested: {result['source']}")
    print(
        f"Stored as: {result['stored_as']} "
        f"({result['chars']} chars, {result['lines']} lines)"
    )
    print("Preview:")
    for line in result["preview"]:
        print(f"  {line}")
    print(f"Note: {result['untrusted_input_note']}")
    push_context(f"Ingested report {Path(result['source']).name}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Finance & US Stock Market Tracking CLI")
    parser.add_argument(
        "--version", action="version", version="%(prog)s 0.2.0"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # add subcommand (transactions)
    add_parser = subparsers.add_parser("add", help="Add income or expense transaction")
    add_parser.add_argument("type", choices=["income", "expense"], help="Transaction type")
    add_parser.add_argument("amount", type=float, help="Transaction amount")
    add_parser.add_argument("category", help="Transaction category / description")
    add_parser.add_argument("--date", help="Date in YYYY-MM-DD format (defaults to today)")
    add_parser.set_defaults(func=handle_add)

    # list subcommand
    list_parser = subparsers.add_parser("list", help="List all transactions")
    list_parser.set_defaults(func=handle_list)

    # summary subcommand
    summary_parser = subparsers.add_parser("summary", help="Show financial summary")
    summary_parser.set_defaults(func=handle_summary)

    # market subcommand
    market_parser = subparsers.add_parser("market", help="Track and analyze US Stock Market (S&P 500, Dow Jones, Stocks)")
    market_subparsers = market_parser.add_subparsers(dest="market_command", required=True)

    quote_parser = market_subparsers.add_parser("quote", help="Get real-time quote for symbol (e.g., SPY, DIA, AAPL)")
    quote_parser.add_argument("symbol", help="Stock ticker symbol")
    quote_parser.set_defaults(func=handle_market_quote)

    analyze_parser = market_subparsers.add_parser("analyze", help="Run technical indicators & market analysis for symbol")
    analyze_parser.add_argument("symbol", help="Stock ticker symbol")
    analyze_parser.set_defaults(func=handle_market_analyze)

    # portfolio subcommand
    portfolio_parser = subparsers.add_parser("portfolio", help="Manage and track investment portfolio")
    portfolio_subparsers = portfolio_parser.add_subparsers(dest="portfolio_command", required=True)

    p_add_parser = portfolio_subparsers.add_parser("add", help="Add or update stock holding")
    p_add_parser.add_argument("symbol", help="Stock ticker symbol")
    p_add_parser.add_argument("shares", type=float, help="Number of shares")
    p_add_parser.add_argument("cost_basis", type=float, help="Cost basis per share")
    p_add_parser.set_defaults(func=handle_portfolio_add)

    p_list_parser = portfolio_subparsers.add_parser("list", help="List portfolio positions")
    p_list_parser.set_defaults(func=handle_portfolio_list)

    p_sum_parser = portfolio_subparsers.add_parser("summary", help="Show portfolio valuation and P&L summary")
    p_sum_parser.set_defaults(func=handle_portfolio_summary)

    p_hurdle_parser = portfolio_subparsers.add_parser(
        "hurdle",
        help="Compare portfolio performance against the cash floor (stored hurdle_rate), in dollars",
    )
    p_hurdle_parser.add_argument(
        "--rate",
        type=float,
        help="Override the stored hurdle rate for this run (annual percent, e.g. 4.0)",
    )
    p_hurdle_parser.set_defaults(func=handle_portfolio_hurdle)

    p_analyze_parser = portfolio_subparsers.add_parser("analyze", help="Detailed portfolio analysis with beta, yield, and risk metrics")
    p_analyze_parser.set_defaults(func=handle_portfolio_analyze)

    p_tax_parser = portfolio_subparsers.add_parser("tax-lots", help="List open tax lots")
    p_tax_parser.add_argument("--symbol", help="Optional symbol filter")
    p_tax_parser.set_defaults(func=handle_portfolio_tax_lots)

    p_tax_add = portfolio_subparsers.add_parser("tax-add", help="Record a purchase tax lot")
    p_tax_add.add_argument("symbol", help="Stock ticker symbol")
    p_tax_add.add_argument("shares", type=float, help="Number of shares")
    p_tax_add.add_argument("price", type=float, help="Purchase price per share")
    p_tax_add.add_argument("--date", help="Purchase date YYYY-MM-DD")
    p_tax_add.add_argument("--fees", type=float, default=0.0, help="Fees/commissions")
    p_tax_add.set_defaults(func=handle_portfolio_tax_lot_add)

    p_tax_realize = portfolio_subparsers.add_parser("realize", help="Realize shares against tax lots (FIFO/LIFO)")
    p_tax_realize.add_argument("symbol", help="Stock ticker symbol")
    p_tax_realize.add_argument("shares", type=float, help="Shares sold")
    p_tax_realize.add_argument("price", type=float, help="Sale price per share")
    p_tax_realize.add_argument("--method", choices=["FIFO", "LIFO"], default="FIFO", help="Realization method")
    p_tax_realize.add_argument("--date", help="Sale date YYYY-MM-DD")
    p_tax_realize.set_defaults(func=handle_portfolio_realize)

    p_div_parser = portfolio_subparsers.add_parser("dividends", help="Analyze forward-looking dividend cash flows")
    p_div_parser.set_defaults(func=handle_portfolio_dividends)

    p_drift_parser = portfolio_subparsers.add_parser("drift", help="Calculate allocation drift vs target weights")
    p_drift_parser.add_argument("targets", nargs="+", help="Target weights as SYMBOL=WEIGHT (e.g. SCHD=0.50 NVDA=0.20 NEE=0.15 JPM=0.15)")
    p_drift_parser.set_defaults(func=handle_portfolio_drift)

    p_reb_parser = portfolio_subparsers.add_parser("rebalance", help="Generate guardrail-compliant rebalance orders")
    p_reb_parser.add_argument("targets", nargs="+", help="Target weights as SYMBOL=WEIGHT (e.g. SCHD=0.50 NVDA=0.20 NEE=0.15 JPM=0.15)")
    p_reb_parser.add_argument("--cash", type=float, default=0.0, help="Available cash to deploy")
    p_reb_parser.add_argument("--max-single", type=float, default=25.0, help="Max single-stock position %%")
    p_reb_parser.add_argument("--max-etf", type=float, default=90.0, help="Max ETF position %%")
    p_reb_parser.set_defaults(func=handle_portfolio_rebalance)

    # macro subcommand
    macro_parser = subparsers.add_parser("macro", help="Track US macroeconomic indicators (FRED)")
    macro_subparsers = macro_parser.add_subparsers(dest="macro_command", required=True)

    macro_overview_parser = macro_subparsers.add_parser("overview", help="Show core macroeconomic dashboard")
    macro_overview_parser.set_defaults(func=handle_macro_overview)

    macro_series_parser = macro_subparsers.add_parser("series", help="Query any specific FRED series ID")
    macro_series_parser.add_argument("series_id", help="FRED series ID (e.g., FEDFUNDS, DGS10, CPIAUCSL)")
    macro_series_parser.set_defaults(func=handle_macro_series)

    # optimize subcommand
    opt_parser = subparsers.add_parser("optimize", help="Optimize portfolio asset allocation weights (MPT)")
    opt_parser.add_argument("--rf", type=float, default=0.04, help="Risk-free rate (default 0.04)")
    opt_parser.set_defaults(func=handle_portfolio_optimize)

    # backtest subcommand
    bt_parser = subparsers.add_parser("backtest", help="Backtest SMA crossover strategy for symbol")
    bt_parser.add_argument("symbol", help="Stock ticker symbol")
    bt_parser.add_argument("--fast", type=int, default=20, help="Fast SMA window (default 20)")
    bt_parser.add_argument("--slow", type=int, default=50, help="Slow SMA window (default 50)")
    bt_parser.set_defaults(func=handle_strategy_backtest)

    # screen subcommand (broader-market: sector universe + purpose tags + actionability)
    screen_parser = subparsers.add_parser(
        "screen",
        help="Screen the broader market by sector/purpose (momentum + GARP + purpose tags)",
    )
    screen_parser.add_argument(
        "--sector",
        choices=[
            "Technology",
            "Financial Services",
            "Healthcare",
            "Energy",
            "Industrials",
            "Consumer Defensive",
            "Consumer Cyclical",
            "Utilities",
            "Real Estate",
            "Basic Materials",
            "Communication Services",
        ],
        help="Restrict the universe to one sector",
    )
    screen_parser.add_argument(
        "--purpose",
        choices=["value", "wealth", "safety"],
        help="Present only candidates carrying this purpose tag",
    )
    screen_parser.add_argument(
        "--limit", type=int, default=10, help="Max actionable rows to present (default 10)"
    )
    screen_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Also show held (non-actionable) candidates and why they are held",
    )
    screen_parser.add_argument(
        "--stage",
        metavar="SYM",
        help="Stage a symbol into the PAPER ledger after the 25%% cap check",
    )
    screen_parser.add_argument(
        "--dollars",
        type=float,
        default=100.0,
        help="Paper notional for --stage (default 100; clamped to the 25%% cap)",
    )
    screen_parser.set_defaults(func=handle_stock_screen)

    # report subcommand
    report_parser = subparsers.add_parser("report", help="Generate comprehensive automated market briefing report")
    report_parser.set_defaults(func=handle_report_generate)

    # news subcommand
    news_parser = subparsers.add_parser("news", help="Fetch free broad-market news feed (CNBC/MarketWatch) with sentiment & catalysts")
    news_parser.add_argument("--limit", type=int, default=20, help="Max headlines to show (default 20)")
    news_parser.add_argument("--source", action="append", choices=["cnbc", "marketwatch", "yahoo", "investing"], help="Source(s); repeatable (default: all four)")
    news_parser.add_argument("--no-sentiment", action="store_true", help="Skip aggregate sentiment scoring")
    news_parser.add_argument("--no-catalysts", action="store_true", help="Skip catalyst detection")
    news_parser.add_argument("--links", action="store_true", help="Show article URLs")
    news_parser.set_defaults(func=handle_news_fetch)

    # wrap-up subcommand
    wrap_parser = subparsers.add_parser("wrap-up", help="Execute end-of-session financial wrap-up and clear session memory")
    wrap_parser.set_defaults(func=handle_wrap_up)

    # watchlist subcommand (sandbox predictions)
    wl_parser = subparsers.add_parser("watchlist", help="Log and track sandbox winner/loser training predictions (SPY benchmarked)")
    wl_subparsers = wl_parser.add_subparsers(dest="watchlist_command", required=True)

    wl_add_parser = wl_subparsers.add_parser("add", help="Log a sandbox winner/loser training prediction")
    wl_add_parser.add_argument("symbol", help="Stock ticker symbol")
    wl_add_parser.add_argument("type", choices=["winner", "loser"], help="Prediction type (winner = expect price up, loser = expect price down)")
    wl_add_parser.add_argument("hypothesis", help="Why you expect this outcome (market condition / thesis)")
    wl_add_parser.add_argument("--horizon", type=int, default=30, help="Prediction horizon in days (default 30)")
    wl_add_parser.set_defaults(func=handle_watchlist_add)

    wl_list_parser = wl_subparsers.add_parser("list", help="List all sandbox predictions")
    wl_list_parser.set_defaults(func=handle_watchlist_list)

    wl_eval_parser = wl_subparsers.add_parser("evaluate", help="Track prediction progress vs current price and SPY benchmark")
    wl_eval_parser.set_defaults(func=handle_watchlist_evaluate)

    # memory subcommand
    memory_parser = subparsers.add_parser("memory", help="Manage in-context short-term and long-term memory")
    memory_subparsers = memory_parser.add_subparsers(dest="memory_command", required=True)

    show_parser = memory_subparsers.add_parser("show", help="Show short-term and long-term memory")
    show_parser.set_defaults(func=handle_memory_show)

    rem_parser = memory_subparsers.add_parser("remember", help="Store in long-term memory")
    rem_parser.add_argument("key", help="Memory key")
    rem_parser.add_argument("value", help="Memory value")
    rem_parser.set_defaults(func=handle_memory_remember)

    rec_parser = memory_subparsers.add_parser("recall", help="Recall from long-term memory")
    rec_parser.add_argument("key", nargs="?", help="Optional specific key")
    rec_parser.set_defaults(func=handle_memory_recall)

    fog_parser = memory_subparsers.add_parser("forget", help="Remove from long-term memory")
    fog_parser.add_argument("key", help="Memory key to remove")
    fog_parser.set_defaults(func=handle_memory_forget)

    push_parser = memory_subparsers.add_parser("push", help="Push item to short-term context")
    push_parser.add_argument("item", help="Context item / note")
    push_parser.set_defaults(func=handle_memory_push)

    clear_parser = memory_subparsers.add_parser("clear", help="Clear short-term context")
    clear_parser.set_defaults(func=handle_memory_clear)

    # sector-rotation subcommand
    sr_parser = subparsers.add_parser(
        "sector-rotation",
        help="Rank sector ETFs by relative strength vs SPY with macro regime overlay",
    )
    sr_parser.set_defaults(func=handle_sector_rotation)

    # wrappers subcommand (cross-provider ETF wrapper comparison)
    wrappers_parser = subparsers.add_parser(
        "wrappers",
        help="Compare ETF wrappers for one sector across providers (price granularity, heat, fees, index breadth)",
    )
    wrappers_parser.add_argument(
        "sector",
        help="Sector name, e.g. Healthcare, Consumer Staples, Technology, Energy",
    )
    wrappers_parser.add_argument(
        "--deployable",
        type=float,
        help="Cash available for the position (default: settled cash + cost basis of held positions)",
    )
    wrappers_parser.set_defaults(func=handle_wrappers)

    # paper-rails subcommand (paper exit rails audit)
    rails_parser = subparsers.add_parser(
        "paper-rails",
        help="Audit open paper tickets against the exit rails (ATR stop, fast veto, fundamental veto)",
    )
    rails_parser.set_defaults(func=handle_paper_rails)

    # hunt subcommand
    hunt_parser = subparsers.add_parser(
        "hunt",
        help="Screen dark-horse candidates gated by sector-ETF outperformance",
    )
    hunt_parser.add_argument(
        "--top-sectors", type=int, default=3,
        help="How many leading sectors to consider (default 3)",
    )
    hunt_parser.add_argument(
        "--size", type=int, default=50, help="Candidate pool size (default 50)"
    )
    hunt_parser.add_argument(
        "--stage-paper", action="store_true",
        help="Stage the top qualified candidate in paper trading",
    )
    hunt_parser.add_argument(
        "--dollars", type=float, default=100.0,
        help="Paper budget when staging (default 100)",
    )
    hunt_parser.set_defaults(func=handle_hunt)

    # prune subcommand
    prune_parser = subparsers.add_parser(
        "prune",
        help="Mathematical hard-veto list with tiered amnesty review",
    )
    prune_subparsers = prune_parser.add_subparsers(dest="prune_command", required=True)

    pr_eval = prune_subparsers.add_parser(
        "evaluate", help="Evaluate symbols against veto rules"
    )
    pr_eval.add_argument("symbols", nargs="+", help="Ticker symbol(s)")
    pr_eval.add_argument(
        "--record", action="store_true",
        help="Record vetoed symbols to the prune list",
    )
    pr_eval.set_defaults(func=handle_prune_evaluate)

    pr_list = prune_subparsers.add_parser("list", help="Show the current prune list")
    pr_list.set_defaults(func=handle_prune_list)

    pr_audit = prune_subparsers.add_parser(
        "audit",
        help="Tiered amnesty review (light = weekly fast signals, deep = monthly fundamentals)",
    )
    pr_audit.add_argument(
        "--mode", choices=["light", "deep"], default="light",
        help="light = fast signals only; deep = includes fundamentals",
    )
    pr_audit.set_defaults(func=handle_prune_audit)

    pr_grad = prune_subparsers.add_parser(
        "graduate", help="Remove a symbol from the prune list"
    )
    pr_grad.add_argument("symbol", help="Ticker symbol")
    pr_grad.add_argument("--note", default="", help="Reason for graduation")
    pr_grad.set_defaults(func=handle_prune_graduate)

    pr_bt = prune_subparsers.add_parser(
        "backtest", help="Backtest fast-veto rules; measure false-negative rate"
    )
    pr_bt.add_argument(
        "--symbols", nargs="*", default=None,
        help="Symbols to test (default: liquid multi-sector set)",
    )
    pr_bt.set_defaults(func=handle_prune_backtest)

    # market-forecast subcommand
    mf_parser = subparsers.add_parser(
        "market-forecast",
        help="Unified market briefing: macro, sectors, pruned list, dark horses",
    )
    mf_parser.add_argument(
        "--no-hunt", action="store_true", help="Skip dark-horse screening (faster)"
    )
    mf_parser.set_defaults(func=handle_market_forecast)

    # ingest subcommand
    ing_parser = subparsers.add_parser(
        "ingest", help="Ingest an uploaded research report (PDF/MD/TXT)"
    )
    ing_parser.add_argument("path", help="Path to the report file")
    ing_parser.set_defaults(func=handle_ingest)

    # alert subcommand
    alert_parser = subparsers.add_parser(
        "alert", help="Price alerts: above/below threshold triggers"
    )
    alert_subparsers = alert_parser.add_subparsers(dest="alert_command", required=True)

    al_add = alert_subparsers.add_parser("add", help="Add a price alert")
    al_add.add_argument("symbol", help="Ticker symbol (e.g., SPY)")
    al_add.add_argument("direction", choices=["above", "below"], help="Trigger direction")
    al_add.add_argument("price", type=float, help="Threshold price")
    al_add.add_argument("--note", default="", help="Optional note")
    al_add.add_argument("--expires", default=None, help="Optional expiry date (YYYY-MM-DD)")
    al_add.set_defaults(func=handle_alert_add)

    al_list = alert_subparsers.add_parser("list", help="List alerts")
    al_list.add_argument("--all", action="store_true", help="Include triggered alerts")
    al_list.set_defaults(func=handle_alert_list)

    al_check = alert_subparsers.add_parser(
        "check", help="Evaluate un-triggered alerts against current prices"
    )
    al_check.set_defaults(func=handle_alert_check)

    al_rm = alert_subparsers.add_parser("rm", help="Remove an alert by id")
    al_rm.add_argument("id", type=int, help="Alert id")
    al_rm.set_defaults(func=handle_alert_remove)

    # insider subcommand
    insider_parser = subparsers.add_parser(
        "insider",
        help="Insider & congressional trading report (research only, NOT financial advice)",
    )
    insider_parser.add_argument("symbol", help="Ticker symbol (e.g., NVDA)")
    insider_parser.add_argument(
        "--no-congress", action="store_true", help="Skip congressional disclosures"
    )
    insider_parser.set_defaults(func=handle_insider)

    # exit subcommand (exit planner)
    exit_parser = subparsers.add_parser(
        "exit", help="Exit planner: ratcheting ATR stop plan (stop, invalidation, open risk)"
    )
    exit_parser.add_argument("symbol", help="Ticker symbol")
    exit_parser.add_argument("--shares", type=float, default=None, help="Share count (default: portfolio)")
    exit_parser.add_argument("--cost", type=float, default=None, help="Cost basis per share (default: portfolio)")
    exit_parser.add_argument("--atr", type=float, default=3.0, help="ATR multiple for the stop (default 3.0)")
    exit_parser.set_defaults(func=handle_exit)

    # risk subcommand (portfolio risk manager)
    risk_parser = subparsers.add_parser(
        "risk", help="Risk manager: portfolio heat, per-position open risk, 95%% VaR, caps"
    )
    risk_parser.set_defaults(func=handle_risk)

    # earnings subcommand (earnings analyst)
    earnings_parser = subparsers.add_parser(
        "earnings", help="Earnings analyst: surprise history, revision trend, blackout status"
    )
    earnings_parser.add_argument("symbol", help="Ticker symbol")
    earnings_parser.set_defaults(func=handle_earnings)

    return parser


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
