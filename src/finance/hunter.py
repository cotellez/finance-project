"""Dark-horse discovery engine.

Screens the market for momentum/volume breakouts, applies GARP fundamental
gates and the sanity-check philosophy gate - a single name must beat its
sector's curated ETF AVERAGE or SPY on Sharpe to qualify. Beating neither
but staying within 85% of the sector's best ETF earns a CLOSE warning
(near-miss, retained and reported - never silently dropped). Pruned
symbols are skipped entirely, and qualified candidates graduate through
paper trading before real capital.

Candidates are additionally tagged for purpose (value/wealth/safety) and
assessed against the cash hurdle; those feed the briefing's actionability
post-filter, which never changes qualification - only presentation.
"""

import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from finance.etf_universe import SPDR_PRIMARY, etfs_for_sector, normalize_sector
from finance.logging_setup import get_logger
from finance.pruner import (
    fetch_ticker_info,
    fundamental_veto_reasons,
    load_prune_list,
)
from finance.purpose_tags import assess_actionability, get_hurdle_rate, tag_asset
from finance.sector_rotation import rank_sectors
from finance.stock_data import fetch_daily

logger = get_logger(__name__)

SCREEN_TTL_HOURS = 24
VOLUME_SURGE_MULTIPLE = 2.0
VOLUME_AVG_WINDOW = 30
BREAKOUT_LOOKBACK = 252
BREAKOUT_TOLERANCE = 0.98
HISTORY_PERIOD = "1y"
MIN_CANDIDATE_BARS = 60
GARP_MIN_ROE = 0.15
GARP_MAX_PEG = 1.5
SHARPE_RF = 0.04
COMPARISON_WINDOW = 126
BENCHMARK_ETF = "SPY"
CLOSE_FRACTION = 0.85  # within 85% of the sector's best ETF = CLOSE warning

SECTOR_NAME_TO_ETF: Dict[str, str] = {
    "Technology": "XLK",
    "Financial Services": "XLF",
    "Financials": "XLF",
    "Healthcare": "XLV",
    "Energy": "XLE",
    "Industrials": "XLI",
    "Consumer Defensive": "XLP",
    "Consumer Cyclical": "XLY",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Basic Materials": "XLB",
    "Communication Services": "XLC",
}

FALLBACK_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA",
    "JPM", "BAC", "WFC", "GS",
    "UNH", "LLY", "JNJ", "PFE", "ABBV",
    "XOM", "CVX", "COP",
    "CAT", "DE", "HON", "UNP", "GE",
    "PG", "KO", "PEP", "COST", "WMT",
    "NEE", "DUK", "SO",
    "PLD", "AMT", "SPG",
    "LIN", "APD", "SHW",
    "DIS", "NFLX", "CMCSA",
]


def fetch_screen_candidates(size: int = 50, fallback: Optional[List[str]] = None) -> List[str]:
    """Pull momentum candidates via the Yahoo day-gainers screen.

    Falls back to a curated liquid multi-sector universe when the live
    screen is unavailable so the pipeline never hard-fails offline.
    """
    try:
        import yfinance as yf

        result = yf.screen("day_gainers", size=size)
        quotes = (result or {}).get("quotes") or []
        symbols = [q.get("symbol") for q in quotes if isinstance(q, dict) and q.get("symbol")]
        if symbols:
            return symbols[:size]
        logger.warning("Live screen returned no quotes; using fallback universe.")
    except Exception as e:
        logger.warning("Live screen unavailable (%s); using fallback universe.", e)
    return list(fallback or FALLBACK_UNIVERSE)[:size]


def compute_momentum_metrics(df: pd.DataFrame) -> Dict[str, Any]:
    """Trailing-only momentum metrics: volume surge and 52-week-high proximity."""
    if df is None or df.empty:
        raise ValueError("Price data required for momentum metrics.")
    required = {"adjusted_close", "volume"}
    if not required.issubset(df.columns):
        raise ValueError(f"Price data must include {required}.")

    close = float(df["adjusted_close"].iloc[-1])
    out: Dict[str, Any] = {"bars": int(len(df)), "close": close}

    tail = df.tail(BREAKOUT_LOOKBACK + 1)
    high_52w = float(tail["adjusted_close"].max())
    out["high_52w"] = round(high_52w, 2)
    out["pct_of_52w_high"] = round(close / high_52w, 6) if high_52w > 0 else None
    out["near_52w_high"] = (
        close >= high_52w * BREAKOUT_TOLERANCE if high_52w > 0 else False
    )

    if len(df) > VOLUME_AVG_WINDOW:
        prior = df["volume"].iloc[-(VOLUME_AVG_WINDOW + 1):-1]
        avg_vol = float(prior.mean()) if not prior.empty else 0.0
        last_vol = float(df["volume"].iloc[-1])
        out["volume_surge_ratio"] = round(last_vol / avg_vol, 3) if avg_vol > 0 else None
        out["volume_surge"] = (
            out["volume_surge_ratio"] is not None
            and out["volume_surge_ratio"] >= VOLUME_SURGE_MULTIPLE
        )
    else:
        out["volume_surge_ratio"] = None
        out["volume_surge"] = False

    for label, window in (("r_1m", 21), ("r_3m", 63)):
        if len(df) > window:
            start = float(df["adjusted_close"].iloc[-window - 1])
            out[label] = round(close / start - 1.0, 6) if start > 0 else None
        else:
            out[label] = None
    return out


def normalize_roe(value: Any) -> Optional[float]:
    """Normalize ROE to a decimal (yfinance serves either 0.15 or 15)."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v / 100.0 if v > 1.5 else v


def garp_gate(info: Dict[str, Any]) -> Dict[str, Any]:
    """Growth-at-reasonable-price gate: ROE >= 15%, PEG <= 1.5, growth > 0."""
    roe = normalize_roe((info or {}).get("returnOnEquity"))
    peg = None
    peg_raw = (info or {}).get("pegRatio")
    if peg_raw is not None:
        try:
            peg = float(peg_raw)
        except (TypeError, ValueError):
            peg = None
    growth = (info or {}).get("earningsGrowth")
    if growth is None:
        growth = (info or {}).get("earningsQuarterlyGrowth")
    try:
        growth_f = float(growth) if growth is not None else None
    except (TypeError, ValueError):
        growth_f = None

    failures: List[str] = []
    if roe is None or roe < GARP_MIN_ROE:
        failures.append("roe_below_15pct")
    if peg is None or peg <= 0 or peg > GARP_MAX_PEG:
        failures.append("peg_above_1_5")
    if growth_f is None or growth_f <= 0:
        failures.append("non_positive_growth")

    return {
        "return_on_equity": round(roe, 4) if roe is not None else None,
        "peg_ratio": round(peg, 3) if peg is not None else None,
        "earnings_growth": round(growth_f, 4) if growth_f is not None else None,
        "pass": not failures,
        "failures": failures,
    }


def sharpe_and_cagr(df: pd.DataFrame, rf: float = SHARPE_RF) -> Tuple[Optional[float], Optional[float]]:
    """Annualized Sharpe and CAGR over the frame's trailing history."""
    if df is None or df.empty or len(df) < 30:
        return None, None
    close = df["adjusted_close"].astype(float)
    rets = close.pct_change().dropna()
    if rets.empty or float(rets.std()) <= 0:
        return None, None
    ann_sharpe = (float(rets.mean()) * 252 - rf) / (float(rets.std()) * math.sqrt(252))
    start = float(close.iloc[0])
    end = float(close.iloc[-1])
    if start <= 0 or end <= 0:
        return ann_sharpe, None
    years = len(close) / 252.0
    cagr = (end / start) ** (1.0 / years) - 1.0 if years > 0 else None
    return round(ann_sharpe, 4), (round(cagr, 6) if cagr is not None else None)


def _gate_frame(
    symbol: str,
    period: str,
    frame_cache: Optional[Dict[str, Optional[pd.DataFrame]]],
    fetcher=None,
) -> Optional[pd.DataFrame]:
    """Fetch-or-reuse a comparison frame (fetch budget: once per symbol).

    ``frame_cache`` is scoped to a single run (created by ``run_hunt`` and
    passed down), never module-global, so tests and short-lived CLI calls
    cannot observe stale frames.
    """
    key = (symbol, period)
    if frame_cache is not None and key in frame_cache:
        return frame_cache[key]
    fetch = fetcher or fetch_daily
    try:
        df = fetch(symbol, period=period)
    except Exception as e:  # noqa: BLE001 - degrade to missing comparison
        logger.warning("Comparison fetch failed for %s: %s", symbol, e)
        df = None
    if frame_cache is not None:
        frame_cache[key] = df
    return df


def etf_sanity_gate(
    symbol: str,
    sector_etfs: List[str],
    df_sym: Optional[pd.DataFrame] = None,
    spy_symbol: str = BENCHMARK_ETF,
    window: int = COMPARISON_WINDOW,
    frame_cache: Optional[Dict[str, Optional[pd.DataFrame]]] = None,
    fetcher=None,
) -> Dict[str, Any]:
    """Sanity-check gate: beat the sector ETF AVERAGE or SPY on Sharpe.

    Replaces the old hard lock (beat one SPDR ETF on Sharpe AND CAGR):

    - **qualified**: symbol Sharpe > max(sector ETF average, SPY Sharpe).
    - **close** (warning): below baseline but within 15% of the sector's
      BEST ETF Sharpe in ABSOLUTE terms. The band is
      ``(1 - CLOSE_FRACTION) * abs(best_sharpe)``: multiplying a negative
      best Sharpe by 0.85 would make the threshold STRICTER than the best
      ETF and silently suppress genuine near-misses. Reported with the
      distance - a near-miss, not a pass, never silently dropped.
    - **reject**: everything else.

    CAGR vs the sector's best ETF is reported for context (Q3: "report
    performance vs the highest-performing ETF in that sector") but does
    not decide the gate. Missing comparison data degrades to whichever
    baseline IS available (sector average and/or SPY); with neither, the
    gate fails loudly with ``flag="metric_unavailable"``.
    """
    out: Dict[str, Any] = {
        "symbol": symbol,
        "sector_etfs": list(sector_etfs or []),
        "pass": False,
        "close": False,
        "flag": "no_data",
    }
    sym_df = df_sym if df_sym is not None else _gate_frame(symbol, HISTORY_PERIOD, frame_cache, fetcher)
    if sym_df is None or sym_df.empty:
        return out

    sector_syms = [s for s in dict.fromkeys(sector_etfs or []) if s and s != spy_symbol]
    compare_syms = sector_syms + ([spy_symbol] if spy_symbol else [])
    if not compare_syms:
        out["flag"] = "no_comparison_etf"
        return out

    sharpes: Dict[str, Optional[float]] = {}
    cagrs: Dict[str, Optional[float]] = {}
    for etf in compare_syms:
        etf_df = _gate_frame(etf, HISTORY_PERIOD, frame_cache, fetcher)
        if etf_df is None or etf_df.empty or len(etf_df) < window:
            continue
        s, c = sharpe_and_cagr(etf_df.tail(window), rf=SHARPE_RF)
        sharpes[etf] = s
        cagrs[etf] = c

    if not sharpes:
        out["flag"] = "metric_unavailable"
        return out

    if len(sym_df) < window:
        out["flag"] = "insufficient_history"
        return out
    sym_sharpe, sym_cagr = sharpe_and_cagr(sym_df.tail(window), rf=SHARPE_RF)
    if sym_sharpe is None:
        out["flag"] = "metric_unavailable"
        return out

    sector_sharpes = {s: sharpes[s] for s in sector_syms if sharpes.get(s) is not None}
    sector_avg = (
        round(sum(sector_sharpes.values()) / len(sector_sharpes), 4)
        if sector_sharpes
        else None
    )
    spy_sharpe = sharpes.get(spy_symbol)

    # Baseline: whichever benchmarks are available, take the stricter one.
    baselines = []
    if sector_avg is not None:
        baselines.append(("sector_avg", sector_avg))
    if spy_sharpe is not None:
        baselines.append(("spy", spy_sharpe))
    if not baselines:
        out["flag"] = "metric_unavailable"
        return out
    baseline_kind, baseline = max(baselines, key=lambda kv: kv[1])

    # "Best in sector" excludes SPY (it is the market, not a sector fund).
    if sector_sharpes:
        best_etf = max(sector_sharpes, key=lambda k: sector_sharpes[k])
        best_sharpe = sector_sharpes[best_etf]
    else:  # degraded: only SPY fetched
        best_etf, best_sharpe = spy_symbol, spy_sharpe

    # Absolute band: for a negative best Sharpe, 0.85 * best is a HIGHER
    # (stricter) bar than best itself, which would drop real near-misses.
    close_band = (1.0 - CLOSE_FRACTION) * abs(best_sharpe)
    close_threshold = best_sharpe - close_band
    qualified = sym_sharpe > baseline
    close = (not qualified) and sym_sharpe >= close_threshold

    out.update(
        {
            "symbol_sharpe": round(sym_sharpe, 4),
            "symbol_cagr": round(sym_cagr, 6) if sym_cagr is not None else None,
            "baseline_kind": baseline_kind,
            "baseline_sharpe": round(baseline, 4),
            "sector_avg_sharpe": sector_avg,
            "spy_sharpe": round(spy_sharpe, 4) if spy_sharpe is not None else None,
            "best_etf": best_etf,
            "best_etf_sharpe": round(best_sharpe, 4),
            "best_etf_cagr": (
                round(cagrs[best_etf], 6) if cagrs.get(best_etf) is not None else None
            ),
            "close_threshold": round(close_threshold, 4),
            "close_band": round(close_band, 4),
            "distance_from_best": round(sym_sharpe - best_sharpe, 4),
            # Ratio only meaningful when the reference is positive;
            # negative denominators turn "pct of best" into nonsense.
            "pct_of_best": (
                round(sym_sharpe / best_sharpe, 4) if best_sharpe > 0 else None
            ),
            "pass": qualified,
            "close": close,
            "flag": None if qualified else ("close_to_etf" if close else "etf_gate_fail"),
        }
    )
    return out


def beats_sector_etf(
    symbol: str,
    etf_symbol: str,
    window: int = COMPARISON_WINDOW,
    df_sym: Optional[pd.DataFrame] = None,
    df_etf: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """Legacy single-ETF comparison: symbol must beat one ETF on Sharpe AND CAGR.

    Kept for backward compatibility (exported API, wrapper research). The
    qualification gate is now :func:`etf_sanity_gate` - beat the sector
    ETF average or SPY, with a CLOSE warning inside 85% of the best.
    """
    sym_df = df_sym if df_sym is not None else fetch_daily(symbol, period=HISTORY_PERIOD)
    etf_df = df_etf if df_etf is not None else fetch_daily(etf_symbol, period=HISTORY_PERIOD)
    if sym_df is None or sym_df.empty or etf_df is None or etf_df.empty:
        return {"symbol": symbol, "etf": etf_symbol, "pass": False, "flag": "no_data"}
    if len(sym_df) < window or len(etf_df) < window:
        return {"symbol": symbol, "etf": etf_symbol, "pass": False, "flag": "insufficient_history"}

    sym_sharpe, sym_cagr = sharpe_and_cagr(sym_df.tail(window))
    etf_sharpe, etf_cagr = sharpe_and_cagr(etf_df.tail(window))
    if None in (sym_sharpe, sym_cagr, etf_sharpe, etf_cagr):
        return {"symbol": symbol, "etf": etf_symbol, "pass": False, "flag": "metric_unavailable"}

    pass_gate = sym_sharpe > etf_sharpe and sym_cagr > etf_cagr
    return {
        "symbol": symbol,
        "etf": etf_symbol,
        "pass": pass_gate,
        "symbol_sharpe": sym_sharpe,
        "etf_sharpe": etf_sharpe,
        "symbol_cagr": sym_cagr,
        "etf_cagr": etf_cagr,
    }


def evaluate_candidate(
    symbol: str,
    info: Optional[Dict[str, Any]] = None,
    df: Optional[pd.DataFrame] = None,
    frame_cache: Optional[Dict[str, Optional[pd.DataFrame]]] = None,
) -> Dict[str, Any]:
    """Full candidate evaluation: momentum, fundamentals veto, GARP, ETF sanity gate.

    Also tags the candidate for purpose (value/wealth/safety) and assesses
    actionability against the cash hurdle. Tags NEVER change ``qualified``
    - they drive the briefing's post-filter presentation only.
    """
    symbol = symbol.upper().strip()
    price_df = df if df is not None else fetch_daily(symbol, period=HISTORY_PERIOD)
    if price_df is None or price_df.empty or len(price_df) < MIN_CANDIDATE_BARS:
        return {"symbol": symbol, "qualified": False, "flag": "no_data"}

    momentum = compute_momentum_metrics(price_df)
    signals = []
    if momentum["near_52w_high"]:
        signals.append("52w_high_breakout")
    if momentum["volume_surge"]:
        signals.append("volume_surge")
    if not signals:
        return {
            "symbol": symbol,
            "qualified": False,
            "flag": "no_momentum_signal",
            "momentum": momentum,
        }

    fundamentals = info if info is not None else fetch_ticker_info(symbol)
    veto = fundamental_veto_reasons(fundamentals)
    if veto:
        return {
            "symbol": symbol,
            "qualified": False,
            "flag": "fundamental_veto",
            "veto_reasons": veto,
            "momentum": momentum,
        }

    garp = garp_gate(fundamentals)
    sector_name = (fundamentals or {}).get("sector")
    etf_list = etfs_for_sector(sector_name)
    if not etf_list:
        # Unknown sector: fall back to the legacy single-ETF map, else fail.
        etf_list = [SECTOR_NAME_TO_ETF[sector_name]] if sector_name in SECTOR_NAME_TO_ETF else []
    if not etf_list:
        return {
            "symbol": symbol,
            "qualified": False,
            "flag": "unknown_sector",
            "garp": garp,
            "momentum": momentum,
        }
    # Backward compat: if only one ETF in the curated list, use it
    # (preserves existing test expectations when the universe degenerates to one fund).
    if len(etf_list) == 1:
        display_etf = etf_list[0]
    else:
        # New behavior: pick the sector's SPDR primary for display,
        # the gate uses the full curated universe.
        canonical = normalize_sector(sector_name)
        display_etf = SPDR_PRIMARY.get(canonical, etf_list[0]) if canonical else etf_list[0]

    gate = etf_sanity_gate(
        symbol, etf_list, df_sym=price_df, frame_cache=frame_cache
    )
    garp_ok = bool(garp["pass"])
    qualified = bool(garp_ok and gate.get("pass"))

    tags = tag_asset(fundamentals)
    # Hurdle uses full-history CAGR; gate["symbol_cagr"] stays 126-day
    # context for the ETF comparison and must NOT drive the cash floor.
    _, full_cagr = sharpe_and_cagr(price_df)
    expected_pct = round(full_cagr * 100.0, 2) if full_cagr is not None else None
    action = assess_actionability(tags, expected_pct, get_hurdle_rate())

    if qualified:
        flag = None
    elif not garp_ok:
        flag = "garp_fail"
    else:
        flag = gate.get("flag") or "etf_gate_fail"

    return {
        "symbol": symbol,
        "qualified": qualified,
        "signals": signals,
        "momentum": momentum,
        "garp": garp,
        "etf_gate": gate,
        "sector": sector_name,
        "etf": display_etf,
        "etf_comparison": etf_list,
        "purpose_tags": tags,
        "actionable": action["actionable"],
        "actionability": action,
        "flag": flag,
    }


def run_hunt(
    top_n: int = 3,
    size: int = 50,
    exclude_pruned: bool = True,
) -> Dict[str, Any]:
    """Orchestrated dark-horse hunt.

    1. Rank sectors for CONTEXT only; report the top N by relative
       strength. Candidates are NOT filtered to those sectors - the
       broader market stays in scope (SPDR ETFs are proxies, not a
       mandate to narrow the stock universe).
    2. Screen candidates; drop anything mathematically pruned.
    3. Two-stage gate: momentum signal first, then fundamentals (veto +
       GARP) and the ETF sanity gate (beat the sector ETF average or SPY;
       within an absolute 15% Sharpe band of the sector's best ETF is
       retained as a CLOSE near-miss instead of being discarded).

    A per-run ``frame_cache`` bounds comparison fetches to once per ETF
    for the whole hunt (fetch budget for the expanded universe).
    """
    ranked = rank_sectors()
    top_sectors = [
        {"symbol": r["symbol"], "sector": r["sector"], "classification": r["classification"]}
        for r in ranked[:top_n]
    ]

    pruned_symbols = set()
    if exclude_pruned:
        pruned_symbols = set(load_prune_list().get("pruned", {}).keys())

    raw_candidates = fetch_screen_candidates(size=size)
    candidates = [s for s in raw_candidates if s.upper().strip() not in pruned_symbols]

    gate_cache: Dict[str, Optional[pd.DataFrame]] = {}
    qualified: List[Dict[str, Any]] = []
    near_miss: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for symbol in candidates:
        try:
            result = evaluate_candidate(symbol, frame_cache=gate_cache)
        except Exception as e:
            rejected.append({"symbol": symbol.upper().strip(), "flag": f"error: {e}"})
            continue
        if result.get("qualified"):
            qualified.append(result)
        elif result.get("flag") == "close_to_etf":
            near_miss.append(result)
        else:
            rejected.append(result)

    return {
        "generated_at": datetime.now().isoformat(),
        "top_sectors": top_sectors,
        "candidates_screened": len(raw_candidates),
        "candidates_after_prune_filter": len(candidates),
        "qualified": qualified,
        "near_miss": near_miss,
        "near_miss_count": len(near_miss),
        "rejected_count": len(rejected),
        "rejected_sample": rejected[:10],
        "next_action": (
            "Graduate qualified candidates through paper trading "
            "(finance hunt --stage-paper) before allocating real capital."
        ),
    }


def stage_for_paper_trade(
    symbol: str,
    price: float,
    dollars: float = 100.0,
    db_path=None,
    source: str | None = None,
    note: str | None = None,
) -> Dict[str, Any]:
    """Stage a qualified candidate into the paper-trading ledger (2A gate).

    ``source``/``note`` flow into paper_buy as provenance tags (e.g.
    source='feature_trial' when the entry timer opened the position).
    """
    if price <= 0 or dollars <= 0:
        raise ValueError("Price and dollars must be positive.")
    shares = round(dollars / price, 6)
    from finance.paper_trading import paper_buy

    return paper_buy(
        symbol.upper().strip(),
        float(price),
        shares,
        db_path=db_path,
        source=source,
        note=note,
    )
