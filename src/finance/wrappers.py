"""Cross-provider ETF wrapper comparison.

The project historically researched sector ETFs through State Street's SPDR
line only (``sector_rotation.SECTOR_ETFS``). That is a research *scope*
choice, not a rule: nothing in the guardrails requires a State Street fund.
The same sector exposure is available from Vanguard, Fidelity, Schwab,
Invesco and iShares, and the wrapper can materially change the outcome at
small portfolio sizes.

What the wrapper can and cannot change
--------------------------------------
**Cannot: heat per dollar.** Heat is driven by the sector's ATR, not by the
fund company. Two funds tracking the same stocks have the same ATR%, so the
same open risk per dollar deployed. The small differences the shared stop
engine shows between wrappers are an artifact of *where the ratchet last
set* (the engine anchors the stop to prior highs over its coverage window),
not a durable property of the fund. A fresh entry gets the same ``3 x ATR``
for every wrapper in a sector.

**Can: capital efficiency.** With whole shares, a $700 deployable in a
$188 fund leaves ~22% of the money stranded as idle cash earning nothing,
while the same money in a $59 fund strands ~3%. Idle cash is a direct,
certain loss against the user's cash floor (hurdle rate), so share-price
granularity is the one wrapper lever that reliably pays.

**Can: fee drag and spread.** Expense ratios differ by ~0.01-0.03% between
providers; over a decade on a $5,500 book that is single-digit dollars, so
it is a tiebreaker, not a driver. Bid/ask spread matters more than fee at
this size because it is paid on every trade.

**Can: index breadth.** Same sector name, different index: State Street's
Select Sector indices are large-cap only, while Fidelity's MSCI USA IMI
indices include mid and small caps. That changes both the single-name
concentration (LLY is 16.9% of XLV but 14.6% of FHLC) and the volatility
profile.

Read-only research: this module never mutates the ledger, never sizes a
position, and never influences guardrails. It answers "if I want this
sector, which fund should I actually buy?" so the decision is made on
deployed-capital efficiency rather than on habit.
"""

from typing import Any, Dict, List, Optional

from finance.stock_data import fetch_daily

# Candidate wrappers per sector, across providers. State Street (SPDR) is
# listed first because it is the project's historical default; the point of
# this module is to make the alternatives explicit.
SECTOR_WRAPPERS: Dict[str, List[str]] = {
    "Healthcare": ["XLV", "VHT", "FHLC"],
    "Consumer Staples": ["XLP", "VDC", "FSTA"],
    "Technology": ["XLK", "VGT", "FDN", "IYW"],
    "Financials": ["XLF", "VFH"],
    "Energy": ["XLE", "VDE"],
    "Utilities": ["XLU", "VPU"],
    "Industrials": ["XLI", "VIS"],
    "Basic Materials": ["XLB", "VAW", "FMAT"],
    "Real Estate": ["XLRE", "VNQ", "FREL"],
    "Consumer Discretionary": ["XLY", "VCR", "FDIS"],
    "Communication Services": ["XLC", "VOX", "FCOM"],
}

# Wrapper -> (provider, index family). Index family drives the breadth
# difference that shows up in single-name concentration.
WRAPPER_META: Dict[str, Dict[str, str]] = {
    "XLV": {"provider": "State Street", "index": "S&P Health Care Select Sector"},
    "VHT": {"provider": "Vanguard", "index": "MSCI US IMI Health Care"},
    "FHLC": {"provider": "Fidelity", "index": "MSCI US IMI Health Care"},
    "XLP": {"provider": "State Street", "index": "S&P Consumer Staples Select Sector"},
    "VDC": {"provider": "Vanguard", "index": "MSCI US IMI Consumer Staples"},
    "FSTA": {"provider": "Fidelity", "index": "MSCI US IMI Consumer Staples"},
    "XLK": {"provider": "State Street", "index": "S&P Technology Select Sector"},
    "VGT": {"provider": "Vanguard", "index": "MSCI US IMI Information Technology"},
    "FDN": {"provider": "First Trust", "index": "Dow Jones Technology Select"},
    "IYW": {"provider": "iShares", "index": "Russell 1000 Technology"},
    "XLF": {"provider": "State Street", "index": "S&P Financial Select Sector"},
    "VFH": {"provider": "Vanguard", "index": "MSCI US IMI Financials"},
    "XLE": {"provider": "State Street", "index": "S&P Energy Select Sector"},
    "VDE": {"provider": "Vanguard", "index": "MSCI US IMI Energy"},
    "XLU": {"provider": "State Street", "index": "S&P Utilities Select Sector"},
    "VPU": {"provider": "Vanguard", "index": "MSCI US IMI Utilities"},
    "XLI": {"provider": "State Street", "index": "S&P Industrials Select Sector"},
    "VIS": {"provider": "Vanguard", "index": "MSCI US IMI Industrials"},
    "XLB": {"provider": "State Street", "index": "S&P Materials Select Sector"},
    "VAW": {"provider": "Vanguard", "index": "MSCI US IMI Materials"},
    "FMAT": {"provider": "Fidelity", "index": "MSCI US IMI Materials"},    "XLRE": {"provider": "State Street", "index": "S&P Real Estate Select Sector"},
    "VNQ": {"provider": "Vanguard", "index": "MSCI US IMI Real Estate"},
    "FREL": {"provider": "Fidelity", "index": "MSCI US IMI Real Estate"},
    "XLY": {"provider": "State Street", "index": "S&P Consumer Discretionary Select Sector"},
    "VCR": {"provider": "Vanguard", "index": "MSCI US IMI Consumer Discretionary"},
    "FDIS": {"provider": "Fidelity", "index": "MSCI US IMI Consumer Discretionary"},
    "XLC": {"provider": "State Street", "index": "S&P Communication Services Select Sector"},
    "VOX": {"provider": "Vanguard", "index": "MSCI US IMI Communication Services"},
    "FCOM": {"provider": "Fidelity", "index": "MSCI US IMI Communication Services"},
}

# A wrapper whose top holding exceeds this share of the fund is flagged as
# concentrated: the user is buying a single-name bet inside an "ETF".
TOP_HOLDING_CONCENTRATION = 0.15


def _provider_and_index(symbol: str) -> Dict[str, str]:
    meta = WRAPPER_META.get(symbol, {})
    return {
        "provider": meta.get("provider", "Unknown"),
        "index": meta.get("index", "Unknown"),
    }


def _fund_profile(symbol: str) -> Dict[str, Any]:
    """Expense ratio, yield, spread and fund family from the yfinance profile."""
    profile: Dict[str, Any] = {
        "expense_ratio": None,
        "dividend_yield": None,
        "bid": None,
        "ask": None,
        "avg_volume": None,
        "fund_family": None,
    }
    try:
        import yfinance as yf

        info = yf.Ticker(symbol).info or {}
    except Exception:
        return profile

    er = info.get("netExpenseRatio")
    if isinstance(er, (int, float)):
        profile["expense_ratio"] = float(er)

    dy = info.get("dividendYield")
    if isinstance(dy, (int, float)):
        profile["dividend_yield"] = float(dy)

    bid, ask = info.get("bid"), info.get("ask")
    if (
        isinstance(bid, (int, float))
        and isinstance(ask, (int, float))
        and ask > 0
        and ask >= bid  # a crossed/stale quote is not a usable spread
    ):
        profile["bid"] = float(bid)
        profile["ask"] = float(ask)

    vol = info.get("averageVolume10days")
    if isinstance(vol, (int, float)):
        profile["avg_volume"] = float(vol)

    profile["fund_family"] = info.get("fundFamily")
    return profile


def _holdings_profile(symbol: str) -> Dict[str, Any]:
    """Top-holding concentration and index breadth from the fund's holdings."""
    out: Dict[str, Any] = {"top_holding": None, "top_holding_pct": None, "n_holdings": None}
    try:
        import yfinance as yf

        data = yf.Ticker(symbol).funds_data
        holdings = getattr(data, "top_holdings", None)
        if holdings is None or len(holdings) == 0:
            return out

        rows = []
        if hasattr(holdings, "to_dict"):
            # pandas DataFrame with a Symbol index
            for idx, row in holdings.to_dict("index").items():
                record = dict(row)
                record.setdefault("Symbol", idx)
                rows.append(record)
        elif isinstance(holdings, list):
            for entry in holdings:
                if isinstance(entry, dict):
                    rows.append(entry)

        if not rows:
            return out

        def _pct(row: Dict[str, Any]) -> float:
            try:
                return float(row.get("Holding Percent") or 0.0)
            except (TypeError, ValueError):
                return 0.0

        rows.sort(key=_pct, reverse=True)
        top = rows[0]
        out["top_holding"] = f"{top.get('Symbol', '?')} {top.get('Name', '')}".strip()
        out["top_holding_pct"] = _pct(top)
        out["n_holdings"] = len(rows)
    except Exception:
        return out
    return out


def _price_and_volatility(symbol: str) -> Dict[str, Any]:
    """Latest price, ATR and ATR% from the shared daily-frame provider."""
    from finance.risk_guardrails import calculate_atr

    df = fetch_daily(symbol, period="1y")
    if df is None or df.empty:
        raise ValueError(f"No price data for {symbol}; refusing to report a wrapper on stale data.")
    price = float(df["adjusted_close"].iloc[-1])
    atr = float(calculate_atr(df).iloc[-1])
    return {
        "price": price,
        "atr": atr,
        "atr_pct": atr / price * 100.0 if price else 0.0,
        "stop_distance_pct": 3.0 * atr / price * 100.0 if price else 0.0,
        "as_of": df.index[-1].date().isoformat(),
    }


def compare_wrappers(
    sector: str,
    deployable: float,
    candidates: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare every available wrapper for one sector.

    ``deployable`` is the cash available for the position. The comparison
    reports, per wrapper: price, whole shares affordable, capital stranded
    as idle cash, heat per $1,000 deployed (ATR-driven), expense ratio,
    yield, spread, top-holding concentration and the index family.
    """
    key = _sector_key(sector)
    tickers = candidates if candidates is not None else SECTOR_WRAPPERS.get(key, [])
    if not tickers:
        raise ValueError(
            f"No wrappers known for sector '{sector}'. Known sectors: "
            + ", ".join(sorted(SECTOR_WRAPPERS))
        )
    if deployable <= 0:
        raise ValueError("deployable must be positive.")

    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for symbol in tickers:
        try:
            pv = _price_and_volatility(symbol)
        except Exception as exc:
            errors.append(f"{symbol}: {exc}")
            continue
        profile = _fund_profile(symbol)
        holdings = _holdings_profile(symbol)
        meta = _provider_and_index(symbol)

        price = pv["price"]
        shares = int(deployable // price) if price else 0
        spent = shares * price
        stranded = deployable - spent

        spread_bp = None
        bid, ask = profile.get("bid"), profile.get("ask")
        if bid and ask and ask >= bid and ask > 0:
            mid = (bid + ask) / 2.0
            if mid > 0:
                spread_bp = (ask - bid) / mid * 10000.0

        rows.append(
            {
                "symbol": symbol,
                "provider": meta["provider"],
                "index": meta["index"],
                "price": price,
                "atr_pct": pv["atr_pct"],
                "stop_distance_pct": pv["stop_distance_pct"],
                "heat_per_1000": pv["stop_distance_pct"] * 10.0,
                "shares_affordable": shares,
                "deployed": spent,
                "stranded_cash": stranded,
                "stranded_pct": stranded / deployable * 100.0 if deployable else 0.0,
                "expense_ratio": profile.get("expense_ratio"),
                "dividend_yield": profile.get("dividend_yield"),
                "spread_bp": spread_bp,
                "avg_volume": profile.get("avg_volume"),
                "top_holding": holdings.get("top_holding"),
                "top_holding_pct": holdings.get("top_holding_pct"),
                "n_holdings": holdings.get("n_holdings"),
                "concentrated": bool(
                    holdings.get("top_holding_pct")
                    and holdings["top_holding_pct"] >= TOP_HOLDING_CONCENTRATION
                ),
                "as_of": pv["as_of"],
            }
        )

    rows.sort(key=lambda r: r["stranded_cash"])
    return {
        "sector": key,
        "deployable": deployable,
        "wrappers": rows,
        "errors": errors,
        "notes": _sector_notes(key),
    }


def _sector_key(sector: str) -> str:
    """Normalize a sector name to the canonical key."""
    text = str(sector).strip()
    for known in SECTOR_WRAPPERS:
        if known.lower() == text.lower():
            return known
    alias = {
        "health": "Healthcare",
        "healthcare": "Healthcare",
        "health care": "Healthcare",
        "staples": "Consumer Staples",
        "consumer staples": "Consumer Staples",
        "tech": "Technology",
        "technology": "Technology",
        "financials": "Financials",
        "financial": "Financials",
        "energy": "Energy",
        "utilities": "Utilities",
        "industrials": "Industrials",
        "materials": "Basic Materials",
        "basic materials": "Basic Materials",
        "real estate": "Real Estate",
        "re": "Real Estate",
        "discretionary": "Consumer Discretionary",
        "consumer discretionary": "Consumer Discretionary",
        "comm": "Communication Services",
        "communication": "Communication Services",
        "communication services": "Communication Services",
    }
    if text.lower() in alias:
        return alias[text.lower()]
    return text


def _sector_notes(sector: str) -> List[str]:
    """Standing caveats that apply to a sector's wrapper comparison."""
    notes = [
        "Heat per $1,000 is set by the SECTOR's ATR, not the fund company - "
        "wrappers of the same sector have the same heat per dollar.",
        "The shared stop engine anchors to prior highs, so small stop-distance "
        "differences between wrappers are an artifact of where the ratchet "
        "last set; a fresh entry gets the same 3xATR for every wrapper.",
        "Capital efficiency (stranded idle cash) is the durable wrapper lever "
        "at this portfolio size - idle cash earns nothing against the hurdle rate.",
        "Expense-ratio differences are single-digit dollars over a decade at "
        "this book size; spread and index breadth matter more.",
    ]
    if sector == "Healthcare":
        notes.append(
            "State Street Select Sector indices are large-cap only; Fidelity's "
            "MSCI USA IMI indices include mid and small caps, which lowers "
            "single-name concentration (LLY is ~17% of XLV vs ~15% of FHLC)."
        )
    return notes


def render_wrapper_report(report: Dict[str, Any]) -> str:
    """Render a wrapper comparison for the CLI."""
    lines: List[str] = []
    deployable = report["deployable"]
    lines.append(f"=== Wrapper comparison: {report['sector']} ===")
    lines.append(
        f"Deployable: ${deployable:,.2f} | whole shares only | "
        "ranked by capital stranded as idle cash"
    )
    lines.append(
        f"{'ETF':<6} | {'Provider':<13} | {'Price':>9} | {'Sh':>3} | {'Deployed':>10} | "
        f"{'Stranded':>9} | {'Idle%':>6} | {'Heat/$1k':>9} | {'ER':>6} | {'Yield':>6} | {'Spread':>7}"
    )
    lines.append("-" * 116)

    for row in report["wrappers"]:
        er = f"{row['expense_ratio']:.3f}%" if row["expense_ratio"] is not None else "n/a"
        yld = f"{row['dividend_yield']:.2f}%" if row["dividend_yield"] is not None else "n/a"
        spread = f"{row['spread_bp']:.1f}bp" if row["spread_bp"] is not None else "n/a"
        lines.append(
            f"{row['symbol']:<6} | {row['provider']:<13} | {row['price']:>9,.2f} | "
            f"{row['shares_affordable']:>3} | {row['deployed']:>10,.2f} | "
            f"{row['stranded_cash']:>9,.2f} | {row['stranded_pct']:>5.1f}% | "
            f"{row['heat_per_1000']:>8,.2f} | {er:>6} | {yld:>6} | {spread:>7}"
        )

    lines.append("")
    for row in report["wrappers"]:
        flag = ""
        if row["concentrated"] and row["top_holding_pct"]:
            flag = (
                f"  [!] top holding {row['top_holding_pct'] * 100:.1f}% "
                f"({row['top_holding']}) - single-name concentration"
            )
        lines.append(
            f"  {row['symbol']:<6} {row['index']}"
            + (f" | {row['n_holdings']} holdings" if row["n_holdings"] else "")
            + (f" | avg vol {row['avg_volume']:,.0f}" if row["avg_volume"] else "")
            + flag
        )

    if report["notes"]:
        lines.append("")
        lines.append("Notes:")
        for note in report["notes"]:
            lines.append(f"  - {note}")

    if report["errors"]:
        lines.append("")
        lines.append("Errors:")
        for err in report["errors"]:
            lines.append(f"  ! {err}")

    return "\n".join(lines)
