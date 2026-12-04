"""Hurdle-rate comparison: portfolio performance measured against a cash floor.

The standing philosophy: a portfolio that does not beat a high-yield savings
account is losing money to opportunity cost. This module turns that into a
real-dollar comparison:

    actual $ = market value - cost basis + cash dividends received
    hurdle $ = cost basis x ((1 + r) ^ (days / 365) - 1)
    spread $ = actual $ - hurdle $

``r`` is the stored floor rate (``hurdle_rate`` in long-term memory, in
annual percent) and ``days`` is the capital-weighted holding period derived
from the ledger's purchase dates.

Everything is computed from local files - the transaction ledger for
purchase dates and dividends, the positions file for shares and cost basis.
No network calls are made here.

Fail-loud by construction: if the ledger's purchase lots do not reconcile to
the positions file (shares and cost basis), that symbol is EXCLUDED from the
comparison and a warning is raised. A hedge calculation on unreconciled data
would be worse than no calculation at all.
"""

import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

COST_TOLERANCE = 0.05
SHARE_TOLERANCE = 1e-6
DAYS_PER_YEAR = 365.0
PROVISIONAL_DAYS = 365
MIN_MEANINGFUL_DAYS = 90

_BUY_RE = re.compile(
    r"^Bought\s+(?P<symbol>[A-Za-z][A-Za-z0-9.\-]*)\s*:?\s*(?P<lots>.*)$",
    re.IGNORECASE,
)
_LOT_RE = re.compile(r"(?P<shares>[0-9]*\.?[0-9]+)?\s*@\s*(?P<price>[0-9]*\.?[0-9]+)")


def _parse_date(value: Any) -> Optional[date]:
    """Parse an ISO date (or ISO datetime) from a ledger field."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_lot_text(lots_text: str, amount: float) -> List[Tuple[float, float]]:
    """Extract (shares, price) pairs from the lot text of a 'Bought ...' entry.

    Handles the ledger's real shapes: ``43 @ 34.30 + 1 @ 34.235`` (several
    lots), ``32 @ 32.64`` (one lot), and ``@ 342.6`` (share count omitted).
    When the share count is omitted it is derived from the transaction
    amount, so a single-fill entry such as "Bought JPM @ 342.6" for $685.20
    resolves to 2 shares rather than 1.
    """
    if not lots_text:
        return []
    pairs: List[Tuple[Optional[float], float]] = []
    for match in _LOT_RE.finditer(lots_text):
        shares_txt = match.group("shares")
        price = float(match.group("price"))
        shares = float(shares_txt) if shares_txt else None
        pairs.append((shares, price))

    if not pairs:
        return []

    known_cost = sum(shares * price for shares, price in pairs if shares is not None)
    unknown = [i for i, (shares, _) in enumerate(pairs) if shares is None]
    if unknown:
        remaining = amount - known_cost
        if remaining > 0:
            per_lot = remaining / len(unknown)
            for i in unknown:
                pairs[i] = (per_lot / pairs[i][1], pairs[i][1])
        else:
            for i in unknown:
                pairs[i] = (0.0, pairs[i][1])

    return [(shares, price) for shares, price in pairs if shares is not None and shares > 0]


def parse_purchase_entries(transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Parse ledger expense entries that record security purchases.

    Each returned entry carries the symbol, the purchase date, the amount
    actually paid, the parsed lots, and the computed lot cost.
    """
    entries: List[Dict[str, Any]] = []
    for tx in transactions or []:
        if not isinstance(tx, dict):
            continue
        if tx.get("type") != "expense":
            continue
        category = tx.get("category")
        if not isinstance(category, str):
            continue
        match = _BUY_RE.match(category.strip())
        if not match:
            continue
        try:
            amount = float(tx.get("amount", 0.0))
        except (TypeError, ValueError):
            continue
        lots = _parse_lot_text(match.group("lots"), amount)
        entries.append(
            {
                "symbol": match.group("symbol").upper(),
                "date": _parse_date(tx.get("date")),
                "amount": amount,
                "lots": lots,
                "cost": sum(shares * price for shares, price in lots),
            }
        )
    return entries


def group_purchase_entries(
    transactions: List[Dict[str, Any]]
) -> Dict[str, List[Dict[str, Any]]]:
    """Group purchase entries by symbol, preserving ledger order."""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for entry in parse_purchase_entries(transactions):
        grouped.setdefault(entry["symbol"], []).append(entry)
    return grouped


def parse_dividends(
    transactions: List[Dict[str, Any]], symbols: List[str]
) -> Dict[str, float]:
    """Sum cash dividends received per symbol (held symbols only).

    Ledger income rows record dividends as free-text categories such as
    "SCHD cash dividend 09/28".     Only rows naming a currently-held symbol
    and mentioning a dividend are counted.
    """
    wanted = {s.upper() for s in symbols}
    totals: Dict[str, float] = {}
    for tx in transactions or []:
        if not isinstance(tx, dict) or tx.get("type") != "income":
            continue
        category = tx.get("category")
        if not isinstance(category, str) or "div" not in category.lower():
            continue
        try:
            amount = float(tx.get("amount", 0.0))
        except (TypeError, ValueError):
            continue
        for symbol in wanted:
            if re.search(rf"\b{re.escape(symbol)}\b", category, re.IGNORECASE):
                totals[symbol] = totals.get(symbol, 0.0) + amount
                break
    return totals


def reconcile_symbol(
    symbol: str, position: Dict[str, Any], entries: List[Dict[str, Any]]
) -> Tuple[bool, str]:
    """Check the ledger's purchase lots against the recorded position.

    Returns (ok, reason). Shares and cost basis must both reconcile within
    tolerance; a mismatch means the hedge comparison for that symbol cannot
    be trusted and the symbol must be excluded.
    """
    if not entries:
        return False, "no purchase entries in the ledger"

    ledger_shares = sum(shares for entry in entries for shares, _ in entry["lots"])
    ledger_cost = sum(entry["cost"] for entry in entries)
    position_shares = float(position["shares"])
    position_cost = position_shares * float(position["cost_basis"])

    if abs(ledger_shares - position_shares) > SHARE_TOLERANCE:
        return False, (
            f"ledger holds {ledger_shares:g} shares but the position file holds "
            f"{position_shares:g}"
        )
    # The position file stores cost basis rounded to 2dp, so the expected
    # rounding drift grows with the share count. Tolerate that drift rather
    # than excluding a symbol over a cent of rounding.
    tolerance = max(COST_TOLERANCE, position_shares * 0.005 + 0.005)
    if abs(ledger_cost - position_cost) > tolerance:
        return False, (
            f"ledger cost ${ledger_cost:,.2f} does not match position cost "
            f"${position_cost:,.2f}"
        )
    return True, ""


def _weighted_days(
    entries: List[Dict[str, Any]], as_of: date, warnings: List[str]
) -> Tuple[float, Optional[date], float]:
    """Capital-weighted average holding period (days), earliest date, capital.

    Capital is weighted by the cash actually paid per purchase entry, so a
    large later buy counts for more elapsed time than a small early one.
    """
    total_weight = 0.0
    weighted_sum = 0.0
    earliest: Optional[date] = None
    for entry in entries:
        bought = entry["date"]
        if bought is None:
            warnings.append(
                f"{entry['symbol']}: a purchase entry has no usable date and was skipped"
            )
            continue
        if bought > as_of:
            warnings.append(
                f"{entry['symbol']}: purchase dated {bought.isoformat()} is in the future and was skipped"
            )
            continue
        days = (as_of - bought).days
        weight = entry["amount"]
        total_weight += weight
        weighted_sum += weight * days
        if earliest is None or bought < earliest:
            earliest = bought
    if total_weight <= 0:
        return 0.0, earliest, 0.0
    return weighted_sum / total_weight, earliest, total_weight


def hurdle_report(
    positions: List[Dict[str, Any]],
    current_prices: Dict[str, float],
    transactions: List[Dict[str, Any]],
    hurdle_rate_pct: float,
    as_of: Optional[date] = None,
) -> Dict[str, Any]:
    """Build the hurdle-rate comparison for the whole book and per symbol.

    ``hurdle_rate_pct`` is the annual floor rate in percent (4.0 means 4%).
    """
    as_of = as_of or date.today()
    rate = float(hurdle_rate_pct) / 100.0
    warnings: List[str] = []

    grouped = group_purchase_entries(transactions)
    dividends = parse_dividends(transactions, [p["symbol"] for p in positions])

    symbols: List[Dict[str, Any]] = []
    book_cost = 0.0
    book_actual = 0.0
    book_hurdle = 0.0
    book_days_weighted = 0.0
    book_capital = 0.0
    earliest: Optional[date] = None

    for position in positions:
        symbol = str(position["symbol"]).upper()
        shares = float(position["shares"])
        basis = float(position["cost_basis"])
        cost = shares * basis

        if symbol not in current_prices or current_prices[symbol] is None:
            warnings.append(
                f"{symbol}: no current price available; excluded from the comparison "
                "(no zero defaults)"
            )
            continue

        entries = grouped.get(symbol, [])
        ok, reason = reconcile_symbol(symbol, position, entries)
        if not ok:
            warnings.append(f"{symbol}: ledger does not reconcile ({reason}); excluded")
            continue

        days, sym_earliest, capital = _weighted_days(entries, as_of, warnings)
        if days <= 0:
            warnings.append(f"{symbol}: no elapsed holding period; excluded")
            continue

        price = float(current_prices[symbol])
        value = shares * price
        pnl = value - cost
        div = dividends.get(symbol, 0.0)
        actual = pnl + div
        hurdle = cost * ((1.0 + rate) ** (days / DAYS_PER_YEAR) - 1.0)
        spread = actual - hurdle
        total_return = actual / cost if cost else 0.0
        annualized = ((1.0 + total_return) ** (DAYS_PER_YEAR / days) - 1.0) * 100.0
        period_floor = ((1.0 + rate) ** (days / DAYS_PER_YEAR) - 1.0) * 100.0

        symbols.append(
            {
                "symbol": symbol,
                "shares": shares,
                "cost": cost,
                "value": value,
                "price": price,
                "pnl": pnl,
                "dividends": div,
                "actual": actual,
                "hurdle": hurdle,
                "spread": spread,
                "holding_days": days,
                "total_return_pct": total_return * 100.0,
                "annualized_pct": annualized,
                "annualized_meaningful": days >= MIN_MEANINGFUL_DAYS,
                "period_floor_pct": period_floor,
                "period_vs_floor_pts": total_return * 100.0 - period_floor,
                "vs_floor_pts": annualized - float(hurdle_rate_pct),
            }
        )

        book_cost += cost
        book_actual += actual
        book_hurdle += hurdle
        book_days_weighted += capital * days
        book_capital += capital
        if sym_earliest is not None and (earliest is None or sym_earliest < earliest):
            earliest = sym_earliest

    book: Dict[str, Any] = {}
    if symbols and book_cost > 0 and book_capital > 0:
        book_days = book_days_weighted / book_capital
        book_return = book_actual / book_cost
        book_annualized = (
            (1.0 + book_return) ** (DAYS_PER_YEAR / book_days) - 1.0
        ) * 100.0
        book_period_floor = ((1.0 + rate) ** (book_days / DAYS_PER_YEAR) - 1.0) * 100.0
        book = {
            "cost": book_cost,
            "actual": book_actual,
            "hurdle": book_hurdle,
            "spread": book_actual - book_hurdle,
            "holding_days": book_days,
            "total_return_pct": book_return * 100.0,
            "annualized_pct": book_annualized,
            "annualized_meaningful": book_days >= MIN_MEANINGFUL_DAYS,
            "period_floor_pct": book_period_floor,
            "period_vs_floor_pts": book_return * 100.0 - book_period_floor,
            "vs_floor_pts": book_annualized - float(hurdle_rate_pct),
            "provisional": book_days < PROVISIONAL_DAYS,
        }

    return {
        "hurdle_rate_pct": float(hurdle_rate_pct),
        "as_of": as_of.isoformat(),
        "since": earliest.isoformat() if earliest else None,
        "symbols": symbols,
        "book": book,
        "warnings": warnings,
    }


def render_hurdle_report(report: Dict[str, Any]) -> str:
    """Render the hurdle comparison as text for the CLI."""
    rate = report["hurdle_rate_pct"]
    lines: List[str] = []
    lines.append("")
    lines.append(f"=== Hurdle Rate vs Cash Floor ({rate:.2f}%/yr) ===")
    lines.append(
        f"Since {report['since']} | as of {report['as_of']} | "
        "actual $ = P&L + cash dividends | hurdle $ = same capital in cash at the floor"
    )
    lines.append(
        f"{'Symbol':<7} | {'Cost':>10} | {'Actual $':>10} | {'Hurdle $':>9} | "
        f"{'Spread $':>10} | {'Ann. rate':>9} | {'Days':>5}"
    )
    lines.append("-" * 82)

    for item in report["symbols"]:
        if item.get("annualized_meaningful", True):
            rate_cell = f"{item['annualized_pct']:>8,.2f}%"
        else:
            # Annualizing a very short window produces noise, not information.
            rate_cell = f"{'n/m':>9}"
        lines.append(
            f"{item['symbol']:<7} | {item['cost']:>10,.2f} | {item['actual']:>10,.2f} | "
            f"{item['hurdle']:>9,.2f} | {item['spread']:>10,.2f} | "
            f"{rate_cell} | {item['holding_days']:>5.0f}"
        )

    book = report["book"]
    if not book:
        lines.append("(no comparable history - nothing to compare against the floor)")
    else:
        lines.append("-" * 82)
        if book.get("annualized_meaningful", True):
            book_rate_cell = f"{book['annualized_pct']:>8,.2f}%"
        else:
            book_rate_cell = f"{'n/m':>9}"
        lines.append(
            f"{'BOOK':<7} | {book['cost']:>10,.2f} | {book['actual']:>10,.2f} | "
            f"{book['hurdle']:>9,.2f} | {book['spread']:>10,.2f} | "
            f"{book_rate_cell} | {book['holding_days']:>5.0f}"
        )
        lines.append("")
        verdict = "BEAT" if book["spread"] >= 0 else "MISS"
        lines.append(
            f"Book earned ${book['actual']:,.2f}; the same capital at {rate:.2f}% would have "
            f"earned ${book['hurdle']:,.2f} - {verdict} by ${abs(book['spread']):,.2f}."
        )
        # Period rate is the like-for-like comparison over the same window;
        # the annualized figure is only meaningful once the window is long.
        lines.append(
            f"Over the same {book['holding_days']:.0f} days the book returned "
            f"{book['total_return_pct']:+.2f}% vs {book['period_floor_pct']:+.2f}% in cash: "
            f"{verdict} by {abs(book['period_vs_floor_pts']):.2f} pts."
        )
        if book.get("annualized_meaningful", True):
            lines.append(
                f"Annualized {book['annualized_pct']:+.2f}% vs {rate:.2f}% floor: "
                f"{verdict} by {abs(book['vs_floor_pts']):.2f} pts."
            )
        else:
            lines.append(
                f"Annualized rate is not meaningful yet (window under "
                f"{MIN_MEANINGFUL_DAYS} days) - it would read as "
                f"{book['annualized_pct']:+.2f}%, which is noise, not signal."
            )
        if book.get("provisional"):
            lines.append(
                "PROVISIONAL: the book is younger than 12 months. The first honest verdict "
                "is the 12-month mark."
            )

    if report["warnings"]:
        lines.append("")
        lines.append("Warnings:")
        for warning in report["warnings"]:
            lines.append(f"  ! {warning}")

    return "\n".join(lines)
