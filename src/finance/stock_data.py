"""Free stock market data source using yfinance (Yahoo Finance).

Provides split- and dividend-adjusted daily OHLCV data without a subscription.
Yahoo Finance's "Adj Close" is adjusted for splits and dividends, preserving
price continuity for backtests and technical analysis.
"""

import yfinance as yf
import pandas as pd
from pathlib import Path
from finance.logging_setup import get_logger

logger = get_logger(__name__)

DEFAULT_PERIOD = "2y"
DEFAULT_INTERVAL = "1d"

COLUMN_MAPPING = {
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Adj Close": "adjusted_close",
    "Volume": "volume",
}

REQUIRED_COLUMNS = ["open", "high", "low", "close", "adjusted_close", "volume"]


def fetch_daily(symbol: str, period: str = DEFAULT_PERIOD, interval: str = DEFAULT_INTERVAL) -> pd.DataFrame:
    """Fetch daily OHLCV data for a symbol from Yahoo Finance (free).

    With auto_adjust=True the returned "Close" is already split- and
    dividend-adjusted, so "adjusted_close" is sourced from "Close".

    Args:
        symbol: Ticker symbol (e.g. "SPY").
        period: How far back to fetch (e.g. "1y", "2y", "5y", "max").
        interval: Data interval; default is "1d".

    Returns:
        A normalized DataFrame with DatetimeIndex (ascending) and columns
        open/high/low/close/adjusted_close/volume, or an empty DataFrame if
        no data is returned.

    Raises:
        ValueError: If the DataFrame is missing required columns or the symbol
            yields no rows.
    """
    ticker = yf.Ticker(symbol)
    df = ticker.history(period=period, interval=interval, auto_adjust=True)

    if df is None or df.empty:
        return pd.DataFrame(columns=REQUIRED_COLUMNS)

    required_source = ["Open", "High", "Low", "Close", "Volume"]
    missing = [c for c in required_source if c not in df.columns]
    if missing:
        raise ValueError(
            f"Unexpected Yahoo Finance response for {symbol}; missing columns: {missing}"
        )

    df = df.rename(columns=COLUMN_MAPPING)
    if "adjusted_close" not in df.columns:
        # auto_adjust=True: Close is already the split/dividend-adjusted close.
        df["adjusted_close"] = df["close"]

    df = df[[c for c in REQUIRED_COLUMNS if c in df.columns]].copy()
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df = df.sort_index()
    for col in ["open", "high", "low", "close", "adjusted_close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["close", "adjusted_close"])
    return df


def fetch_frames_bulk(
    symbols: list,
    period: str = DEFAULT_PERIOD,
    interval: str = DEFAULT_INTERVAL,
    max_workers: int = 8,
    max_symbols: int = 64,
    fetcher=None,
) -> dict:
    """Fetch daily frames for many symbols with a bounded thread pool.

    Fetch-budget helper for the expanded ETF universe and the stock
    screener: one bounded parallel pass instead of N serial round trips.

    - Symbols are de-duplicated (order preserved) and truncated to
      ``max_symbols`` with a loud warning - the cap is a hard per-run
      budget, never a silent slowdown.
    - Per-symbol isolation: a failure drops that symbol only and is
      logged; the caller receives every frame that did load.
    - ``fetcher`` exists for offline tests (repo rule 4); it must accept
      ``(symbol, period=..., interval=...)`` like :func:`fetch_daily`.
    """
    fetch = fetcher or fetch_daily
    unique: list = []
    for sym in symbols or []:
        s = str(sym).upper().strip()
        if s and s not in unique:
            unique.append(s)
    if not unique:
        return {}
    if len(unique) > max_symbols:
        logger.warning(
            "Fetch budget cap hit: %d symbols requested, keeping first %d.",
            len(unique),
            max_symbols,
        )
        unique = unique[:max_symbols]

    def _one(sym: str):
        try:
            return fetch(sym, period=period, interval=interval)
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            logger.warning("Frame fetch failed for %s: %s", sym, e)
            return None

    frames: dict = {}
    if len(unique) == 1:
        df = _one(unique[0])
        if df is not None and not df.empty:
            frames[unique[0]] = df
        return frames

    from concurrent.futures import ThreadPoolExecutor, as_completed

    workers = max(1, min(max_workers, len(unique)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_one, sym): sym for sym in unique}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                df = fut.result()
            except Exception as e:  # noqa: BLE001 - defensive
                logger.warning("Frame fetch failed for %s: %s", sym, e)
                continue
            if df is not None and not df.empty:
                frames[sym] = df
    return frames


def fetch_daily_with_fallback(
    symbol: str,
    period: str = DEFAULT_PERIOD,
    interval: str = DEFAULT_INTERVAL,
    db_path: Path = None,
) -> pd.DataFrame:
    """Fetch daily OHLCV data.

    yfinance is the sole data provider. Returns an empty DataFrame if the
    source is unavailable or returns no data so callers can handle missing
    data explicitly rather than fail silently.
    """
    try:
        df = fetch_daily(symbol, period=period, interval=interval)
        if not df.empty:
            return df
        logger.warning("yfinance returned no data for %s.", symbol)
    except Exception as e:
        logger.warning("yfinance failed for %s (%s).", symbol, e)
    return pd.DataFrame(columns=REQUIRED_COLUMNS)
