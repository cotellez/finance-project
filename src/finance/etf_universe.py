"""Curated best-in-class ETF universe: 34 ETFs + SPY across 11 sectors.

Why this exists
---------------
The dark-horse gate used to measure every stock against ONE State Street
(SPDR) ETF per sector. This module widens the *comparison* universe to
3-4 best-in-class ETFs per sector (State Street, Vanguard, iShares,
Fidelity) so a stock must clear the sector's average quality bar - or
SPY - instead of a single wrapper. It also powers the daily briefing's
"Best ETF per Sector" table.

Scope note: ``sector_rotation.SECTOR_ETFS`` (the 11 SPDRs) remains the
ranking scope for relative-strength league tables and the wrapper
research scope (``wrappers.SECTOR_WRAPPERS``). This module is the
comparison universe - a superset, not a replacement. Each sector's
first-listed fund is the SPDR primary (``SPDR_PRIMARY``) used as the
degraded-fetch fallback.

Design rules
------------
- Pure ranking: :func:`rank_best_etf_per_sector` takes frames in and
  returns rows out with NO network calls, so the briefing fetches
  through its own isolated/patched fetcher and tests stay offline
  (repo rule 4).
- Fetch budget: bulk fetching lives in ``stock_data.fetch_frames_bulk``
  (bounded thread pool + hard ``max_symbols`` cap). Partial failure
  degrades per sector - SPDR fallback first, then the sector row is
  dropped into ``errors`` - and never crashes the run.
- Providers are metadata, not rationale (the table shows Provider;
  selection rationale lives only in this docstring).
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from finance.logging_setup import get_logger

logger = get_logger(__name__)

BENCHMARK = "SPY"
HISTORY_PERIOD = "2y"
COMPARISON_WINDOW = 126  # ~6 months; matches hunter.COMPARISON_WINDOW
SHARPE_RF = 0.04  # must match hunter.SHARPE_RF (no import: hunter imports this module)
MAX_PREFETCH_SYMBOLS = 48  # hard per-run fetch cap for the universe table

# Selection rationale (module-level, deliberately not a report column):
#   one liquid, low-cost index fund per major wrapper family per sector;
#   XLK/XLF/... (State Street) anchors each sector for continuity with the
#   existing rotation league table.
ETF_UNIVERSE: List[Dict[str, str]] = [
    # Technology
    {"symbol": "XLK", "sector": "Technology", "provider": "State Street"},
    {"symbol": "VGT", "sector": "Technology", "provider": "Vanguard"},
    {"symbol": "FTEC", "sector": "Technology", "provider": "Fidelity"},
    # Financial Services
    {"symbol": "XLF", "sector": "Financial Services", "provider": "State Street"},
    {"symbol": "VFH", "sector": "Financial Services", "provider": "Vanguard"},
    {"symbol": "IYF", "sector": "Financial Services", "provider": "iShares"},
    # Healthcare
    {"symbol": "XLV", "sector": "Healthcare", "provider": "State Street"},
    {"symbol": "VHT", "sector": "Healthcare", "provider": "Vanguard"},
    {"symbol": "IHF", "sector": "Healthcare", "provider": "iShares"},
    {"symbol": "FHLC", "sector": "Healthcare", "provider": "Fidelity"},
    # Energy
    {"symbol": "XLE", "sector": "Energy", "provider": "State Street"},
    {"symbol": "VDE", "sector": "Energy", "provider": "Vanguard"},
    {"symbol": "IXC", "sector": "Energy", "provider": "iShares"},
    # Industrials
    {"symbol": "XLI", "sector": "Industrials", "provider": "State Street"},
    {"symbol": "VIS", "sector": "Industrials", "provider": "Vanguard"},
    {"symbol": "IYJ", "sector": "Industrials", "provider": "iShares"},
    # Consumer Defensive (staples)
    {"symbol": "XLP", "sector": "Consumer Defensive", "provider": "State Street"},
    {"symbol": "VDC", "sector": "Consumer Defensive", "provider": "Vanguard"},
    {"symbol": "IYK", "sector": "Consumer Defensive", "provider": "iShares"},
    # Consumer Cyclical (discretionary)
    {"symbol": "XLY", "sector": "Consumer Cyclical", "provider": "State Street"},
    {"symbol": "VCR", "sector": "Consumer Cyclical", "provider": "Vanguard"},
    {"symbol": "IYC", "sector": "Consumer Cyclical", "provider": "iShares"},
    # Utilities
    {"symbol": "XLU", "sector": "Utilities", "provider": "State Street"},
    {"symbol": "VPU", "sector": "Utilities", "provider": "Vanguard"},
    {"symbol": "IDU", "sector": "Utilities", "provider": "iShares"},
    # Real Estate
    {"symbol": "XLRE", "sector": "Real Estate", "provider": "State Street"},
    {"symbol": "VNQ", "sector": "Real Estate", "provider": "Vanguard"},
    {"symbol": "IYR", "sector": "Real Estate", "provider": "iShares"},
    # Basic Materials
    {"symbol": "XLB", "sector": "Basic Materials", "provider": "State Street"},
    {"symbol": "VAW", "sector": "Basic Materials", "provider": "Vanguard"},
    {"symbol": "IYM", "sector": "Basic Materials", "provider": "iShares"},
    # Communication Services
    {"symbol": "XLC", "sector": "Communication Services", "provider": "State Street"},
    {"symbol": "VOX", "sector": "Communication Services", "provider": "Vanguard"},
    {"symbol": "IYZ", "sector": "Communication Services", "provider": "iShares"},
]

# Accepted aliases -> canonical (yfinance) sector names. Keys are compared
# case-insensitively after strip().
_SECTOR_ALIASES: Dict[str, str] = {
    "financials": "Financial Services",
    "financial": "Financial Services",
    "financial services": "Financial Services",
    "consumer staples": "Consumer Defensive",
    "staples": "Consumer Defensive",
    "consumer defensive": "Consumer Defensive",
    "consumer discretionary": "Consumer Cyclical",
    "discretionary": "Consumer Cyclical",
    "consumer cyclical": "Consumer Cyclical",
    "materials": "Basic Materials",
    "basic materials": "Basic Materials",
    "tech": "Technology",
    "technology": "Technology",
    "health": "Healthcare",
    "healthcare": "Healthcare",
    "energy": "Energy",
    "industrials": "Industrials",
    "industrial": "Industrials",
    "utilities": "Utilities",
    "utility": "Utilities",
    "reits": "Real Estate",
    "real estate": "Real Estate",
    "realestate": "Real Estate",
    "communication services": "Communication Services",
    "communications": "Communication Services",
    "comm": "Communication Services",
}

# Derived indexes (built once at import; order = ETF_UNIVERSE order).
SECTOR_TO_ETFS: Dict[str, List[str]] = {}
SPDR_PRIMARY: Dict[str, str] = {}
_PROVIDER_BY_SYMBOL: Dict[str, str] = {}
for _entry in ETF_UNIVERSE:
    _sec = _entry["sector"]
    _sym = _entry["symbol"]
    SECTOR_TO_ETFS.setdefault(_sec, []).append(_sym)
    _PROVIDER_BY_SYMBOL[_sym] = _entry["provider"]
    if _sec not in SPDR_PRIMARY:  # only set the primary once per sector
        SPDR_PRIMARY[_sec] = _sym


def normalize_sector(sector: Optional[str]) -> Optional[str]:
    """Map a sector label to its canonical name; None when unknown."""
    if not sector:
        return None
    key = str(sector).strip().lower()
    if key in _SECTOR_ALIASES:
        return _SECTOR_ALIASES[key]
    for canonical in SECTOR_TO_ETFS:
        if canonical.lower() == key:
            return canonical
    return None


def etfs_for_sector(sector: Optional[str]) -> List[str]:
    """Curated ETF symbols for a sector (empty list when unknown).

    Order puts the SPDR primary first so any fetch-budget truncation
    keeps the anchor fund.
    """
    canonical = normalize_sector(sector)
    if canonical is None:
        return []
    return list(SECTOR_TO_ETFS.get(canonical, []))


def provider_for(symbol: str) -> str:
    """Provider metadata for a curated symbol ("Unknown" otherwise)."""
    return _PROVIDER_BY_SYMBOL.get(str(symbol).upper().strip(), "Unknown")


def all_etf_symbols(include_benchmark: bool = False) -> List[str]:
    """Every curated symbol, SPDR primaries first per sector.

    Ordering matters: the bulk fetch cap keeps the first N symbols, so
    anchors survive truncation.
    """
    ordered: List[str] = []
    for sector, symbols in SECTOR_TO_ETFS.items():
        primary = SPDR_PRIMARY.get(sector)
        if primary:
            ordered.append(primary)
        for sym in symbols:
            if sym != primary and sym not in ordered:
                ordered.append(sym)
    if include_benchmark and BENCHMARK not in ordered:
        ordered.append(BENCHMARK)
    return ordered


def _sharpe_cagr(df: pd.DataFrame, window: int = COMPARISON_WINDOW) -> Dict[str, Optional[float]]:
    """Annualized Sharpe and return over the SAME trailing window.

    Mirrors ``hunter.sharpe_and_cagr(df.tail(window))`` exactly so the
    BEST-ETF table ranks by the metric the hunter gate actually uses.
    ``cagr`` is a 126-day annualized return (momentum context), not a
    long-run realized CAGR - the hurdle uses full-history CAGR instead.

    Self-contained (pandas + math only) so this module never imports
    ``hunter`` - hunter imports THIS module for the gate.
    """
    out: Dict[str, Optional[float]] = {"sharpe": None, "cagr": None, "ret_6m": None, "ret_3m": None}
    if df is None or df.empty or "adjusted_close" not in df.columns:
        return out
    close = df["adjusted_close"].astype(float)
    if len(close) < 2:
        return out

    tail = close.tail(window)
    if len(tail) >= 2:
        out["ret_6m"] = float(tail.iloc[-1]) / float(tail.iloc[0]) - 1.0
    t3 = close.tail(63)
    if len(t3) >= 2:
        out["ret_3m"] = float(t3.iloc[-1]) / float(t3.iloc[0]) - 1.0

    rets = tail.pct_change().dropna()
    if len(tail) >= 30 and len(rets) > 0 and float(rets.std()) > 0:
        out["sharpe"] = (float(rets.mean()) * 252 - SHARPE_RF) / (float(rets.std()) * math.sqrt(252))
        out["sharpe"] = round(out["sharpe"], 4)
    if len(tail) >= 2:
        start, end = float(tail.iloc[0]), float(tail.iloc[-1])
        if start > 0 and end > 0:
            years = len(tail) / 252.0
            if years > 0:
                out["cagr"] = round((end / start) ** (1.0 / years) - 1.0, 6)
    return out


def rank_best_etf_per_sector(
    frames: Dict[str, Any],
    window: int = COMPARISON_WINDOW,
    benchmark: str = BENCHMARK,
) -> Dict[str, Any]:
    """Pick the best-performing curated ETF in each sector (PURE).

    ``frames`` maps symbol -> price frame (already fetched by the caller
    through its own isolated fetcher). Sectors with no usable frame land
    in ``errors`` instead of raising, so a partial fetch still renders.

    Best = highest trailing-window Sharpe (rf=4%), the same metric the
    hunter gate uses, so the table and the gate never disagree.
    """
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    bench = frames.get(benchmark)
    bench_metrics = _sharpe_cagr(bench, window) if bench is not None else {}
    bench_ret6 = bench_metrics.get("ret_6m")

    for sector, symbols in SECTOR_TO_ETFS.items():
        candidates: List[Dict[str, Any]] = []
        for sym in symbols:
            df = frames.get(sym)
            if df is None or getattr(df, "empty", True):
                continue
            metrics = _sharpe_cagr(df, window)
            if metrics["sharpe"] is None:
                continue
            candidates.append({"symbol": sym, "metrics": metrics})
        if not candidates:
            errors.append(sector)
            continue
        best = max(candidates, key=lambda c: c["metrics"]["sharpe"])
        sharpes = [c["metrics"]["sharpe"] for c in candidates]
        m = best["metrics"]
        rows.append(
            {
                "sector": sector,
                "symbol": best["symbol"],
                "provider": provider_for(best["symbol"]),
                "sharpe": round(m["sharpe"], 4),
                "cagr": m["cagr"],
                "ret_6m": m["ret_6m"],
                "ret_3m": m["ret_3m"],
                "vs_spy_6m": (
                    m["ret_6m"] - bench_ret6
                    if m["ret_6m"] is not None and bench_ret6 is not None
                    else None
                ),
                "sector_avg_sharpe": round(sum(sharpes) / len(sharpes), 4),
                "sector_best_sharpe": round(max(sharpes), 4),
                "candidates": len(candidates),
            }
        )
    return {"benchmark": benchmark, "rows": rows, "errors": errors}


def best_etf_per_sector(period: str = HISTORY_PERIOD, fetcher=None) -> Dict[str, Any]:
    """Fetch the universe (bulk) and rank it - the network wrapper.

    Fetch budget: one bounded parallel pass capped at
    ``MAX_PREFETCH_SYMBOLS``; failures degrade per sector.
    """
    from finance.stock_data import fetch_frames_bulk

    symbols = all_etf_symbols(include_benchmark=True)
    frames = fetch_frames_bulk(
        symbols, period=period, max_symbols=MAX_PREFETCH_SYMBOLS, fetcher=fetcher
    )
    ranked = rank_best_etf_per_sector(frames)
    return {
        "generated_at": datetime.now().isoformat(),
        "fetched": len(frames),
        "requested": len(symbols),
        **ranked,
    }
