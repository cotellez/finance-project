"""Tests for the insider & congressional tracker (all external calls mocked)."""

import pytest

from finance import insider_tracker as it


class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


# ---------------- company insiders (yfinance mocked) ----------------

def test_insider_summary_parses_rows(monkeypatch):
    import pandas as pd

    df = pd.DataFrame(
        [
            {
                "Transaction Date": "2026-11-01",
                "Insider Name": "J. Dimon",
                "Insider Title": "Chairman & CEO",
                "Transaction Type": "Sell",
                "Shares Traded": 1000,
                "Last Price": 340.0,
                "Value": 340000.0,
            },
            {
                "Transaction Date": "2026-10-15",
                "Insider Name": "CFO",
                "Insider Title": "CFO",
                "Transaction Type": "Buy",
                "Shares Traded": 200,
                "Last Price": 350.0,
                "Value": 70000.0,
            },
        ]
    )

    class FakeTicker:
        def __init__(self, symbol):
            self.insider_transactions = df

    import yfinance as yf

    monkeypatch.setattr(yf, "Ticker", FakeTicker)
    res = it.summarize_insider_activity("jpm")
    assert res["status"] == "ok"
    assert res["summary"]["rows_returned"] == 2
    assert res["summary"]["buys"] == 1 and res["summary"]["sells"] == 1
    # Net: -1000 (Sell) + 200 (Buy)
    assert res["summary"]["net_shares"] == pytest.approx(-800.0)
    assert res["recent"][0]["insider"] == "J. Dimon"


def test_insider_summary_degrades_on_error(monkeypatch):
    import yfinance as yf

    class Boom:
        def __init__(self, symbol):
            raise RuntimeError("yahoo down")

    monkeypatch.setattr(yf, "Ticker", Boom)
    res = it.summarize_insider_activity("NVDA")
    assert res["status"] == "unavailable"
    assert res["recent"] == []


def test_insider_summary_empty(monkeypatch):
    import yfinance as yf
    import pandas as pd

    class Empty:
        def __init__(self, symbol):
            self.insider_transactions = pd.DataFrame()

    monkeypatch.setattr(yf, "Ticker", Empty)
    res = it.summarize_insider_activity("SPY")
    assert res["status"] == "ok"
    assert res["summary"] == {"rows_returned": 0}


# ---------------- congressional trades (requests mocked) ----------------

def test_congress_success_and_cache(monkeypatch, tmp_path):
    payload = {
        "data": [
            {
                "politician_name": "N. Pelosi",
                "chamber": "house",
                "party": "D",
                "state": "CA",
                "transaction_type": "Buy",
                "transaction_date": "2026-11-01",
                "trade_size": "$1,001 - $15,000",
                "ticker": "NVDA",
            }
        ]
    }
    calls = {"n": 0}

    def fake_get(url, params=None, headers=None, timeout=None):
        calls["n"] += 1
        return _Resp(payload)

    import finance.insider_tracker as mod

    monkeypatch.setattr(mod.requests, "get", fake_get)
    cache_db = tmp_path / "cache.db"

    first = it.congress_trades("NVDA", use_cache=False, cache_db=cache_db)
    assert first["status"] == "ok"
    assert first["trades"][0]["politician"] == "N. Pelosi"
    assert first["summary"]["buys"] == 1

    cached = it.congress_trades("NVDA", use_cache=True, cache_db=cache_db)
    assert cached["status"] == "ok"
    assert cached["trades"][0]["politician"] == "N. Pelosi"
    # Second call was served from cache: no additional HTTP hit.
    assert calls["n"] == 1


def test_congress_failure_degrades(monkeypatch, tmp_path):
    def boom(url, params=None, headers=None, timeout=None):
        raise ConnectionError("blocked")

    import finance.insider_tracker as mod

    monkeypatch.setattr(mod.requests, "get", boom)
    res = it.congress_trades("JPM", use_cache=False, cache_db=tmp_path / "c.db")
    assert res["status"] == "unavailable"
    assert res["trades"] == []
    assert "blocked" in res["note"]


def test_congress_bad_symbol(tmp_path):
    with pytest.raises(ValueError, match="Symbol is required"):
        it.congress_trades("", use_cache=False, cache_db=tmp_path / "c.db")


def test_insider_report_combines(monkeypatch, tmp_path):
    import yfinance as yf
    import pandas as pd

    class Empty:
        def __init__(self, symbol):
            self.insider_transactions = pd.DataFrame()

    monkeypatch.setattr(yf, "Ticker", Empty)

    def boom(url, params=None, headers=None, timeout=None):
        raise ConnectionError("no net")

    import finance.insider_tracker as mod

    monkeypatch.setattr(mod.requests, "get", boom)
    report = it.insider_report("spy", include_congress=True)
    assert report["symbol"] == "SPY"
    assert report["insiders"]["status"] == "ok"
    assert report["congress"]["status"] == "unavailable"
