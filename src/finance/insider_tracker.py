"""Insider & congressional trading tracker ("Pelosi tracker").

Research-only aggregation of who is buying and selling:

- Company insiders: via yfinance (insider transactions + 6-month summary).
- Members of Congress (STOCK Act filings): via the public CapitolTrades
  endpoint, wrapped in cache-with-TTL and defensive degradation. This is an
  UNOFFICIAL data source; failures return status "unavailable" instead of
  raising, so callers (CLI, daily review) never crash on it.

NOT financial advice: disclosure lags are weeks-to-months, disclosed trades
are often months stale, and officials routinely use blind trusts. Data is
context, never an entry signal.
"""

import math
from pathlib import Path

import requests

from finance.cache import DEFAULT_CACHE_DB, cache_response, get_cached_response
from finance.logging_setup import get_logger

logger = get_logger(__name__)

CAPITOLTRADES_URL = "https://api.capitoltrades.com/v2/trades"
DEFAULT_TTL_HOURS = 24
REQUEST_TIMEOUT = 15
MAX_ROWS = 20


def _finite(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def summarize_insider_activity(symbol: str) -> dict:
    """Summarize company insider (officer/director/10% owner) activity via yfinance.

    Returns {"symbol", "status", "recent": [...], "summary": {...}} and NEVER
    raises on empty/odd payloads (returns status "unavailable" instead).
    """
    import yfinance as yf

    symbol = str(symbol or "").upper().strip()
    if not symbol:
        raise ValueError("Symbol is required.")
    recent = []
    summary = {}
    try:
        ticker = yf.Ticker(symbol)
        df = getattr(ticker, "insider_transactions", None)
        if df is not None and hasattr(df, "empty") and not df.empty:
            for _, row in df.head(MAX_ROWS).iterrows():
                recent.append(
                    {
                        "date": str(row.get("Transaction Date", "")),
                        "insider": str(row.get("Insider Name", "")),
                        "title": str(row.get("Insider Title", "")),
                        "type": str(row.get("Transaction Type", "")),
                        "shares": _finite(row.get("Shares Traded")),
                        "price": _finite(row.get("Last Price")),
                        "value": _finite(row.get("Value")),
                    }
                )
            summary = {
                "rows_returned": len(recent),
                "net_shares": round(
                    sum((t["shares"] or 0.0) * (-1.0 if "S" in (t["type"] or "").upper() else 1.0) for t in recent),
                    2,
                ),
                "buys": sum(1 for t in recent if "B" in (t["type"] or "").upper()),
                "sells": sum(1 for t in recent if "S" in (t["type"] or "").upper()),
            }
        else:
            summary = {"rows_returned": 0}
    except Exception as e:
        logger.debug("insider_transactions fetch failed for %s: %s", symbol, e)
        return {"symbol": symbol, "status": "unavailable", "recent": [], "summary": {}, "error": str(e)}

    return {"symbol": symbol, "status": "ok", "recent": recent, "summary": summary}


def _normalize_congress_trade(raw: dict) -> dict:
    """Map a CapitolTrades JSON object into a stable internal shape (defensive)."""
    return {
        "politician": str(raw.get("politician_name") or raw.get("politician") or ""),
        "chamber": str(raw.get("chamber") or ""),
        "party": str(raw.get("party") or ""),
        "state": str(raw.get("state") or ""),
        "type": str(raw.get("transaction_type") or raw.get("trade_type") or ""),
        "date": str(raw.get("transaction_date") or raw.get("trade_date") or ""),
        "amount_range": str(raw.get("trade_size") or raw.get("amount") or ""),
        "asset": str(raw.get("asset_name") or raw.get("ticker") or ""),
    }


def congress_trades(
    symbol: str,
    ttl_hours: int = DEFAULT_TTL_HOURS,
    use_cache: bool = True,
    cache_db: Path = DEFAULT_CACHE_DB,
) -> dict:
    """Recent disclosed congressional trades for ``symbol`` (CapitolTrades, unofficial).

    Cached with TTL per project rate-limit rules. Any network/parse failure
    degrades to {"status": "unavailable"} with the reason attached.
    """
    symbol = str(symbol or "").upper().strip()
    if not symbol:
        raise ValueError("Symbol is required.")
    key = f"congress_trades:{symbol}"
    if use_cache:
        cached = get_cached_response(key, ttl_hours=ttl_hours, db_path=cache_db)
        if cached is not None:
            return cached

    try:
        resp = requests.get(
            CAPITOLTRADES_URL,
            params={"ticker": symbol, "page_size": MAX_ROWS},
            headers={"User-Agent": "finance-project/0.1"},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        result = {
            "symbol": symbol,
            "status": "unavailable",
            "trades": [],
            "note": f"CapitolTrades fetch failed: {e}",
        }
        cache_response(key, result, db_path=cache_db)
        return result

    # Payload shape is undocumented; accept {"data": [...]} or a bare list.
    raw_trades = payload.get("data", []) if isinstance(payload, dict) else payload
    if not isinstance(raw_trades, list):
        raw_trades = []
    trades = [_normalize_congress_trade(t) for t in raw_trades[:MAX_ROWS] if isinstance(t, dict)]
    result = {
        "symbol": symbol,
        "status": "ok" if trades else "no_data",
        "trades": trades,
        "summary": {
            "count": len(trades),
            "buys": sum(1 for t in trades if "buy" in t["type"].lower()),
            "sells": sum(1 for t in trades if "sell" in t["type"].lower()),
        },
    }
    cache_response(key, result, db_path=cache_db)
    return result


def insider_report(symbol: str, include_congress: bool = True) -> dict:
    """Combined report: company insiders + congressional disclosures for one symbol."""
    symbol = str(symbol or "").upper().strip()
    report = {"symbol": symbol, "insiders": summarize_insider_activity(symbol)}
    if include_congress:
        report["congress"] = congress_trades(symbol)
    return report
