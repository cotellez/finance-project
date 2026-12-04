"""Broader-market stock screener: sector-by-sector universe + purpose tags.

Why this exists
---------------
The dark-horse hunter rides Yahoo's ``day_gainers`` screen - today's noisy
movers only. This screener walks a curated liquid universe (4 large caps
per sector, the same 11 sectors as the ETF universe, plus an optional
day-gainers overlay) so quiet value/wealth/safety names surface too.
"Venture into the full market" means looking sector by sector, not just
at whatever popped today.

Pipeline (per candidate)
------------------------
1. Price frames fetched in ONE bounded parallel pass (fetch budget:
   ``MAX_SCREEN_SYMBOLS`` hard cap, ``stock_data.fetch_frames_bulk``).
2. Momentum/volatility score via the existing ``screener.score_stocks``.
3. GARP gate (``hunter.garp_gate``): ROE >= 15%, PEG <= 1.5, growth > 0.
4. Purpose tags (``purpose_tags.tag_asset``): deterministic value/wealth/
   safety rules.
5. Hurdle check: full-history (2y) CAGR must clear the cash floor. A
   6-month annualized return is momentum context ONLY, never a hurdle input
   (annualizing 6 months squares a short-window move into false precision).

Presentation is a POST-filter: ``screen()`` returns ``rows`` (actionable)
separately from ``held`` (everything else) - nothing is deleted, held
candidates stay visible via ``--verbose`` because they may become
actionable later.

Compliance (repo rules 5/6): this module NEVER proposes a buy. Output
carries the graduation path - stage through paper trading
(``stage_for_paper_trade``) first, and any sizing must pass
``risk_guardrails.validate_position_size`` concentration caps (25%
single stock / 90% diversified ETF).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from finance.hunter import garp_gate, sharpe_and_cagr
from finance.logging_setup import get_logger
from finance.pruner import fetch_ticker_info
from finance.purpose_tags import assess_actionability, get_hurdle_rate, tag_asset
from finance.screener import score_stocks
from finance.stock_data import fetch_frames_bulk

logger = get_logger(__name__)

MAX_SCREEN_SYMBOLS = 60  # hard per-run fetch budget (universe + overlay)
# Hurdle window MUST be the full 2y so the printed "2Y CAGR" is literal;
# a 1y frame would silently relabel a 1-year return as 2-year.
HISTORY_PERIOD = "2y"

# Curated liquid large caps, 4 per sector (same 11 sectors as etf_universe).
SCREEN_UNIVERSE: Dict[str, List[str]] = {
    "Technology": ["AAPL", "MSFT", "NVDA", "AVGO"],
    "Financial Services": ["JPM", "BAC", "WFC", "GS"],
    "Healthcare": ["UNH", "LLY", "JNJ", "ABBV"],
    "Energy": ["XOM", "CVX", "COP", "SLB"],
    "Industrials": ["CAT", "DE", "HON", "UNP"],
    "Consumer Defensive": ["PG", "KO", "PEP", "COST"],
    "Consumer Cyclical": ["AMZN", "MCD", "NKE", "LOW"],
    "Utilities": ["NEE", "DUK", "SO", "AEP"],
    "Real Estate": ["PLD", "AMT", "SPG", "O"],
    "Basic Materials": ["LIN", "APD", "SHW", "ECL"],
    "Communication Services": ["GOOGL", "META", "DIS", "NFLX"],
}


def _held_row(
    score_row: Dict[str, Any],
    sym: str,
    rate: float,
    reasons: List[str],
    info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """A scored-but-not-presented row, retained with machine-readable reasons."""
    tags = tag_asset(info) if info else []
    return {
        **score_row,
        "symbol": sym,
        "sector": (info or {}).get("sector"),
        "purpose_tags": tags,
        "expected_return_pct": None,
        "garp_pass": False,
        "garp_failures": [],
        "actionable": False,
        "actionability": {
            "actionable": False,
            "reasons": list(reasons),
            "tags": tags,
            "expected_return_pct": None,
            "hurdle_rate": rate,
        },
    }


def universe_symbols(sector: Optional[str] = None) -> List[str]:
    """Curated symbols, optionally narrowed to one (canonical) sector."""
    from finance.etf_universe import normalize_sector

    if sector is None:
        return [s for symbols in SCREEN_UNIVERSE.values() for s in symbols]
    canonical = normalize_sector(sector)
    if canonical is None:
        raise ValueError(
            f"Unknown sector {sector!r}; expected one of: "
            + ", ".join(sorted(SCREEN_UNIVERSE))
        )
    # Map canonical (yfinance) name onto the universe keys.
    for key, symbols in SCREEN_UNIVERSE.items():
        if normalize_sector(key) == canonical:
            return list(symbols)
    return []


def fetch_candidates(
    sector: Optional[str] = None,
    include_gainers: bool = True,
) -> List[str]:
    """Build the screened symbol list within the fetch budget.

    Starts from the curated sector universe (deterministic) and overlays
    Yahoo's day-gainers when available; the combined list is truncated to
    ``MAX_SCREEN_SYMBOLS`` by ``fetch_frames_bulk``.
    """
    symbols = universe_symbols(sector)
    if include_gainers and sector is None:
        from finance.hunter import fetch_screen_candidates

        for sym in fetch_screen_candidates(size=25):
            if sym and sym.upper() not in symbols:
                symbols.append(sym.upper())
    return symbols


def screen(
    sector: Optional[str] = None,
    purpose: Optional[str] = None,
    limit: int = 10,
    include_gainers: bool = True,
    hurdle_rate: Optional[float] = None,
    fetcher: Optional[Callable] = None,
    info_fetcher: Optional[Callable] = None,
) -> Dict[str, Any]:
    """Screen the broader market and split actionable from held.

    Returns a dict with:
      - ``rows``: actionable candidates (tagged AND clear the hurdle),
        best score first - the ONLY list the briefing presents.
      - ``held``: everything evaluated but not presented, each with
        machine-readable ``actionability`` reasons (verbose mode).
      - ``counts``: screened / scored / actionable / held / filtered.

    ``purpose`` filters post-tagging (a held candidate filtered out by
    purpose is still retained in ``held``). ``hurdle_rate`` defaults to
    the stored cash floor (memory ``hurdle_rate``, else 4.0%).
    """
    from finance.etf_universe import normalize_sector

    if purpose is not None and purpose not in ("value", "wealth", "safety"):
        raise ValueError(f"Unknown purpose {purpose!r}; expected value|wealth|safety.")

    rate = get_hurdle_rate() if hurdle_rate is None else float(hurdle_rate)
    info_fetch = info_fetcher or fetch_ticker_info

    symbols = fetch_candidates(sector, include_gainers=include_gainers)
    frames = fetch_frames_bulk(
        symbols, period=HISTORY_PERIOD, max_symbols=MAX_SCREEN_SYMBOLS, fetcher=fetcher
    )
    scores = {row["ticker"]: row for row in score_stocks(frames)}

    rows: List[Dict[str, Any]] = []
    held: List[Dict[str, Any]] = []
    no_fundamentals: List[str] = []
    for sym in sorted(scores, key=lambda s: scores[s]["composite_score"], reverse=True):
        df = frames.get(sym)
        try:
            info = info_fetch(sym)
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            logger.warning("Fundamentals unavailable for %s: %s", sym, e)
            info = None
        if not info:
            no_fundamentals.append(sym)
            held.append(_held_row(scores[sym], sym, rate, ["no_fundamentals"]))
            continue

        sym_sector = info.get("sector")
        if sector is not None:
            canonical = normalize_sector(sym_sector)
            wanted = normalize_sector(sector)
            if canonical != wanted:
                reason = "unknown_sector" if canonical is None else "sector_mismatch"
                held.append(_held_row(scores[sym], sym, rate, [reason], info))
                continue

        garp = garp_gate(info)
        tags = tag_asset(info)
        # Hurdle uses the full fetched history (2y default). Annualizing a
        # 126-day tail would square a 6-month move and fabricate precision.
        _, cagr = sharpe_and_cagr(df) if df is not None else (None, None)
        expected_pct = round(cagr * 100.0, 2) if cagr is not None else None
        action = assess_actionability(tags, expected_pct, rate)

        row = {
            **scores[sym],
            "symbol": sym,
            "sector": sym_sector,
            "garp_pass": bool(garp["pass"]),
            "garp_failures": garp["failures"],
            "purpose_tags": tags,
            "expected_return_pct": expected_pct,
            "actionable": action["actionable"],
            "actionability": action,
        }
        if not action["actionable"]:
            held.append(row)
            continue
        if purpose is not None and purpose not in tags:
            # Tagged, clears the hurdle, but not the requested purpose:
            # retained as held (post-filter, never lost).
            row["actionable"] = False
            row["actionability"] = {
                **action,
                "reasons": [f"purpose_filter_{purpose}"],
            }
            held.append(row)
            continue
        rows.append(row)

    rows.sort(key=lambda r: r["composite_score"], reverse=True)
    presented = rows[: max(0, limit)]
    overflow = rows[max(0, limit) :]
    for r in overflow:
        # Actionable but beyond --limit: retained as held, reason explicit.
        r["actionable"] = False
        r["actionability"] = {
            **r["actionability"],
            "reasons": ["beyond_limit"],
        }
    held_out = overflow + held

    return {
        "generated_at": datetime.now().isoformat(),
        "params": {
            "sector": sector,
            "purpose": purpose,
            "limit": limit,
            "include_gainers": include_gainers,
            "hurdle_rate": rate,
        },
        "rows": presented,
        "held": held_out,
        "counts": {
            "symbols_requested": len(symbols),
            "priced": len(frames),
            "scored": len(scores),
            "actionable": len(rows),
            "presented": len(presented),
            "held": len(held_out),
            "no_fundamentals": len(no_fundamentals),
        },
        "no_fundamentals": no_fundamentals,
        "compliance": (
            "Research output only - no buy is proposed here. Graduate via "
            "paper trading first (finance screen --stage <SYM>), and size "
            "within concentration caps: 25% single stock / 90% diversified ETF."
        ),
        "next_action": (
            "Presented rows are actionable; held rows stay available with "
            "--verbose and may become actionable later."
        ),
    }
