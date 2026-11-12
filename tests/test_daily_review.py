"""Offline tests for scripts/daily_review.py (local Task Scheduler briefing).

All network entry points are monkeypatched on the loaded module so the
suite runs fully offline per repo rule 4.
"""

import importlib.util
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "daily_review.py"

spec = importlib.util.spec_from_file_location("daily_review", SCRIPT)
daily_review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(daily_review)

FIXED_NOW = datetime(2026, 11, 3, 7, 0, 0)


def make_df(n=60, start=100.0, end=110.0):
    prices = np.linspace(start, end, n)
    idx = pd.date_range("2026-06-01", periods=n, freq="B")
    return pd.DataFrame(
        {
            "open": prices,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "adjusted_close": prices,
            "volume": np.full(n, 1_000_000.0),
        },
        index=idx,
    )


def fake_report(regime="Positive Curve (Expansion)", top="XLV"):
    sectors = [
        {
            "rank": 1,
            "symbol": top,
            "sector": "Healthcare",
            "rs": {"rs_1m": 0.12, "rs_3m": 0.15, "rs_6m": 0.22},
            "rs_composite": 0.165,
            "classification": "Strong Bullish",
        },
        {
            "rank": 2,
            "symbol": "XLI",
            "sector": "Industrials",
            "rs": {"rs_1m": 0.01, "rs_3m": -0.076, "rs_6m": -0.068},
            "rs_composite": -0.045,
            "classification": "Bearish Rotation",
        },
    ]
    return {
        "generated_at": FIXED_NOW.isoformat(),
        "benchmark": "SPY",
        "macro_regime": {
            "regime": regime,
            "details": {
                "yield_curve_2s10s": {"value": 0.38, "date": "2026-10-30"},
                "rate_tone": "stable",
                "risk_tone": "Risk-On",
            },
        },
        "sectors": sectors,
    }


def fake_stop_fn(df, **kwargs):
    out = df.copy()
    out["trailing_stop"] = 100.0
    return out


@pytest.fixture
def offline(monkeypatch):
    """Patch every network/IO entry point; capture toast + push calls."""
    calls = {"toast": [], "push": 0, "stage": []}

    monkeypatch.setattr(daily_review, "build_sector_report", fake_report)
    monkeypatch.setattr(daily_review, "load_prune_list", lambda: {"pruned": {}})
    monkeypatch.setattr(
        daily_review,
        "run_hunt",
        lambda: {
            "qualified": [
                {"symbol": "ABC", "sector": "Technology", "signals": ["volume_surge"]}
            ],
            "rejected": [],
        },
    )
    monkeypatch.setattr(
        daily_review,
        "load_portfolio",
        lambda: [{"symbol": "SCHD", "shares": 106.0, "cost_basis": 34.23}],
    )
    monkeypatch.setattr(daily_review, "fetch_daily", lambda sym, *a, **k: make_df())
    monkeypatch.setattr(daily_review, "atr_trailing_stop", fake_stop_fn)
    monkeypatch.setattr(daily_review, "fetch_earnings_date", lambda sym: None)
    monkeypatch.setattr(
        daily_review,
        "load_ledger",
        lambda *a, **k: {"cash": 2000.0, "positions": {}, "fills": []},
    )
    monkeypatch.setattr(
        daily_review,
        "stage_for_paper_trade",
        lambda symbol, price, dollars=100.0, db_path=None, source=None, note=None: calls["stage"].append(
            {"symbol": symbol, "price": price, "source": source, "note": note}
        )
        or {"symbol": symbol, "shares": round(dollars / price, 4), "price": price},
    )
    monkeypatch.setattr(daily_review, "list_alerts", lambda *a, **k: [])
    monkeypatch.setattr(
        daily_review,
        "toast",
        lambda title, message, runner=None: calls["toast"].append((title, message))
        or True,
    )
    monkeypatch.setattr(
        daily_review,
        "push_context",
        lambda item: calls.__setitem__("push", calls["push"] + 1),
    )
    return calls


# ---------------------------------------------------------------------------
# compute_health
# ---------------------------------------------------------------------------
def test_compute_health_statuses():
    holdings = [{"symbol": "AAA", "shares": 1.0}]
    cases = [
        (110.0, "OK"),
        (101.0, "NEAR_STOP"),
        (99.0, "BREACHED"),
    ]
    for end, expected in cases:
        rows = daily_review.compute_health(
            holdings,
            fetch_df=lambda s, e=end: make_df(end=e),
            stop_fn=fake_stop_fn,
        )
        assert rows[0]["status"] == expected, f"price end={end}"
    assert rows[0]["dist_pct"] is not None


def test_compute_health_no_data_when_fetch_returns_none():
    holdings = [{"symbol": "AAA", "shares": 1.0}]
    rows = daily_review.compute_health(
        holdings, fetch_df=lambda s: None, stop_fn=fake_stop_fn
    )
    assert rows[0]["status"] == "NO_DATA"


def test_compute_health_isolates_symbol_errors():
    def boom(s):
        raise ValueError("bad series")

    holdings = [
        {"symbol": "GOOD", "shares": 1.0},
        {"symbol": "BAD", "shares": 2.0},
    ]

    def fetch(s):
        if s == "BAD":
            raise RuntimeError("network")
        return make_df()

    rows = daily_review.compute_health(
        holdings, fetch_df=fetch, stop_fn=fake_stop_fn
    )
    by_sym = {r["symbol"]: r for r in rows}
    assert by_sym["GOOD"]["status"] == "OK"
    assert by_sym["BAD"]["status"] == "NO_DATA"
    assert "RuntimeError" in by_sym["BAD"]["detail"]


# ---------------------------------------------------------------------------
# History round-trip + change detection
# ---------------------------------------------------------------------------
def test_history_line_roundtrip():
    summary = daily_review.summarize(
        "Positive Curve (Expansion)",
        fake_report()["sectors"],
        0,
        {"state": "ok", "qualified": 2},
        [],
    )
    line = daily_review.format_history_line(FIXED_NOW, summary)
    parsed = daily_review.parse_history_line(line)
    assert parsed["timestamp"] == "2026-11-03 07:00"
    assert parsed["regime"] == "Positive Curve (Expansion)"
    assert parsed["top"] == "XLV"
    assert parsed["bearish"] == "XLI"
    assert parsed["pruned"] == "0"
    assert parsed["hunt"] == "2"
    assert parsed["health"] == "OK"


def test_diff_summaries_detects_changes():
    prev = {"regime": "A", "top": "XLV", "bearish": "XLI", "pruned": "0"}
    curr = {"regime": "B", "top": "XLE", "bearish": "XLI", "pruned": "0"}
    changes = daily_review.diff_summaries(prev, curr)
    labels = [c[0] for c in changes]
    assert "Regime" in labels and "Top sector" in labels
    assert len(changes) == 2


def test_diff_summaries_identical_is_empty():
    s = {"regime": "A", "top": "XLV", "bearish": "XLI", "pruned": "0"}
    assert daily_review.diff_summaries(dict(s), dict(s)) == []


def test_diff_summaries_ignores_missing_prev_keys():
    prev = {"regime": "A"}  # no top/bearish/pruned keys
    curr = {"regime": "A", "top": "XLV", "bearish": "none", "pruned": "0"}
    assert daily_review.diff_summaries(prev, curr) == []


# ---------------------------------------------------------------------------
# main() end-to-end (offline)
# ---------------------------------------------------------------------------
def test_first_run_writes_all_outputs(offline, tmp_path):
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    assert rc == 0

    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "First run - no baseline." in latest
    assert "SCHD" in latest and "OK" in latest
    assert "Positive Curve (Expansion)" in latest
    assert "ABC" in latest  # hunt output present

    status = (tmp_path / "STATUS.txt").read_text(encoding="utf-8")
    assert status.startswith("OK")

    hist = (tmp_path / "history.log").read_text(encoding="utf-8").strip()
    assert "regime=Positive Curve (Expansion)" in hist
    assert "top=XLV" in hist

    archives = list((tmp_path / "archive").glob("forecast_2026-11-03_0700.txt"))
    assert len(archives) == 1
    assert (tmp_path / "run.log").exists()

    assert offline["push"] == 1
    assert offline["toast"] == []  # first run, no flags


def test_second_run_reports_no_changes_when_identical(offline, tmp_path):
    daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    daily_review.main(
        reports_dir=tmp_path, now=datetime(2026, 11, 3, 14, 30, 0)
    )
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "No material changes since last run." in latest
    assert offline["toast"] == []


def test_second_run_detects_regime_and_leader_change(offline, tmp_path, monkeypatch):
    daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)

    def changed_report():
        return fake_report(regime="Flat Curve (Late Cycle)", top="XLE")

    monkeypatch.setattr(daily_review, "build_sector_report", changed_report)
    daily_review.main(
        reports_dir=tmp_path, now=datetime(2026, 11, 3, 14, 30, 0)
    )

    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "!! CHANGES SINCE LAST RUN !!" in latest
    assert (
        "Regime: Positive Curve (Expansion) -> Flat Curve (Late Cycle)" in latest
    )
    assert "Top sector: XLV -> XLE" in latest

    assert offline["toast"], "action toast should fire on material change"
    title, message = offline["toast"][-1]
    assert "action needed" in title.lower()
    assert "Regime" in message

    # two archive files, both runs recorded
    assert len(list((tmp_path / "archive").glob("forecast_*.txt"))) == 2
    lines = [
        ln
        for ln in (tmp_path / "history.log").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(lines) == 2


def test_core_failure_sets_fail_and_keeps_health(offline, tmp_path, monkeypatch):
    def boom():
        raise RuntimeError("FRED down")

    monkeypatch.setattr(daily_review, "build_sector_report", boom)
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    assert rc == 1

    status = (tmp_path / "STATUS.txt").read_text(encoding="utf-8")
    assert status.startswith("FAIL")
    assert "FRED down" in status

    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "CORE REPORT FAILED" in latest
    assert "FRED down" in latest
    assert "PORTFOLIO HEALTH" in latest  # section C survives core failure
    assert "SCHD" in latest

    assert offline["toast"], "FAIL must toast"
    assert "FAILED" in offline["toast"][-1][0]


def test_hunt_failure_isolated(offline, tmp_path, monkeypatch):
    def boom():
        raise ConnectionError("screen down")

    monkeypatch.setattr(daily_review, "run_hunt", boom)
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    assert rc == 0  # hunt never fails the run

    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "SKIPPED" in latest
    assert "ConnectionError" in latest
    assert "MACRO REGIME" in latest  # core survived

    status = (tmp_path / "STATUS.txt").read_text(encoding="utf-8")
    assert status.startswith("OK")
    assert "degraded: hunt" in status

    hist = (tmp_path / "history.log").read_text(encoding="utf-8")
    assert "hunt=skip" in hist
    assert offline["toast"] == []  # degraded run, no action flags


def test_no_hunt_flag(offline, tmp_path):
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW, no_hunt=True)
    assert rc == 0
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "OFF (--no-hunt)" in latest
    hist = (tmp_path / "history.log").read_text(encoding="utf-8")
    assert "hunt=off" in hist


def test_near_stop_triggers_toast(offline, tmp_path, monkeypatch):
    # price ends at 101 -> 1% above the fixed 100.0 stop -> NEAR_STOP
    monkeypatch.setattr(
        daily_review, "fetch_daily", lambda sym, *a, **k: make_df(end=101.0)
    )
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    assert rc == 0
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "NEAR STOP (within 2%)" in latest
    assert offline["toast"], "near-stop must toast"
    assert "near ATR stop" in offline["toast"][-1][1]


# ---------------------------------------------------------------------------
# Retention + toast robustness
# ---------------------------------------------------------------------------
def test_prune_archive_removes_only_old_files(tmp_path):
    arch = tmp_path / "archive"
    arch.mkdir(parents=True)
    old = arch / "forecast_2026-01-01_0700.txt"
    recent = arch / "forecast_2026-11-02_1430.txt"
    junk = arch / "forecast_not-a-date.txt"
    old.write_text("old", encoding="utf-8")
    recent.write_text("recent", encoding="utf-8")
    junk.write_text("junk", encoding="utf-8")

    removed = daily_review.prune_archive(arch, 60, now=datetime(2026, 11, 3))
    assert removed == 1
    assert not old.exists()
    assert recent.exists()
    assert junk.exists()  # unparseable names are left alone


def test_toast_never_raises_on_runner_failure():
    def bad_runner(*a, **k):
        raise OSError("no powershell")

    assert daily_review.toast("t", "m", runner=bad_runner) is False


def test_toast_escapes_quotes():
    seen = {}

    def ok_runner(cmd, **kwargs):
        seen["cmd"] = cmd

    assert daily_review.toast("T", "it's fine", runner=ok_runner) is True
    assert "it''s fine" in seen["cmd"][-1]


def test_bat_launcher_content():
    text = (ROOT / "daily_review.bat").read_text(encoding="utf-8", errors="replace")
    assert "py -3 scripts\\daily_review.py" in text
    assert "PYTHONIOENCODING=utf-8" in text
    assert "finance-project" in text


# ---------------------------------------------------------------------------
# New-skill sections (scanner / risk / earnings / alerts / trials)
# ---------------------------------------------------------------------------
def long_uptrend_df(n=300, end=110.0, volume=None):
    """Long rising frame: uptrend, near 60-bar highs (breakout-ish), volume flat."""
    prices = np.linspace(80.0, end, n)
    idx = pd.bdate_range("2025-01-01", periods=n)
    df = pd.DataFrame(
        {
            "open": prices,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "adjusted_close": prices,
            "volume": np.full(n, volume if volume is not None else 1_000_000.0),
        },
        index=idx,
    )
    return df


def retest_df():
    """260-bar frame engineered to hit breakout_retest.

    Ramps 80 -> 100 over 251 bars (bar 250 is a 60-bar closing high), then
    eases to ~99.0, keeping the last close within 2% of the breakout level.
    """
    n = 260
    idx = pd.bdate_range("2025-01-01", periods=n)
    ramp = np.linspace(80.0, 100.0, 251)
    tail = np.linspace(100.0, 99.0, 9)
    prices = np.concatenate([ramp, tail])
    df = pd.DataFrame(
        {
            "open": prices,
            "high": prices * 1.005,
            "low": prices * 0.995,
            "close": prices,
            "adjusted_close": prices,
            "volume": np.full(n, 1_000_000.0),
        },
        index=idx,
    )
    return df


def test_fetch_frames_isolates_symbol_errors():
    calls = []

    def fetch(sym):
        calls.append(sym)
        if sym == "BAD":
            raise RuntimeError("down")
        return make_df()

    frames = daily_review.fetch_frames(["GOOD", "BAD"], fetch_df=fetch)
    assert "GOOD" in frames and "BAD" not in frames
    assert calls == ["GOOD", "BAD"]


def test_scan_setups_value_conditional_empty_without_setups():
    state = daily_review.scan_setups(
        [{"symbol": "AAA", "shares": 1.0}],
        frames={"AAA": make_df(), "SPY": make_df()},
    )
    assert state["state"] == "ok"
    assert all(not r.get("setups") for r in state["rows"])


def test_scan_setups_detects_and_attaches_plan():
    frames = {"AAA": retest_df()}
    state = daily_review.scan_setups([{"symbol": "AAA", "shares": 1.0}], frames=frames)
    with_setup = [r for r in state["rows"] if r.get("setups")]
    assert with_setup, "retest frame should surface breakout_retest"
    row = with_setup[0]
    assert "breakout_retest" in row["setups"]
    assert row["plan"].get("plans"), "entry plan attached"


def test_scan_setups_includes_candidates_and_benchmark():
    state = daily_review.scan_setups(
        [{"symbol": "AAA", "shares": 1.0}],
        hunt_rows=[{"symbol": "XYZ"}, {"symbol": "DEF"}],
        frames={"AAA": make_df(), "SPY": make_df(), "XYZ": make_df(), "DEF": make_df()},
    )
    assert set(state["symbols"]) == {"AAA", "SPY", "XYZ", "DEF"}


def test_scan_setups_symbol_error_isolated():
    frames = {"AAA": retest_df(), "BAD": "not-a-frame"}
    state = daily_review.scan_setups(
        [{"symbol": "AAA"}, {"symbol": "BAD"}], frames=frames
    )
    bad_rows = [r for r in state["rows"] if r.get("error")]
    assert bad_rows, "bad frame should be isolated, not fatal"
    assert any(r.get("setups") for r in state["rows"])


def test_risk_dashboard_ok_and_excludes_missing_loudly():
    frames = {"SCHD": make_df()}
    holdings = [
        {"symbol": "SCHD", "shares": 106.0, "cost_basis": 34.23},
        {"symbol": "GHOST", "shares": 5.0, "cost_basis": 10.0},
    ]
    state = daily_review.risk_dashboard(holdings, frames)
    assert state["state"] == "ok"
    assert state["missing"] == ["GHOST"]
    assert state["summary"]["excluded_symbols"] == ["GHOST"]
    assert len(state["summary"]["positions"]) == 1


def test_risk_dashboard_skips_when_no_frames():
    state = daily_review.risk_dashboard(
        [{"symbol": "SCHD", "shares": 1.0, "cost_basis": 34.0}], {}
    )
    assert state["state"] == "skip"


def test_earnings_headsup_window_filter(monkeypatch):
    monkeypatch.setattr(
        daily_review,
        "fetch_earnings_date",
        lambda sym: {"NEAR": "2026-11-08", "FAR": "2027-06-01", "BAD": "not-a-date"}[sym],
    )
    holdings = [{"symbol": "NEAR"}, {"symbol": "FAR"}, {"symbol": "BAD"}]
    rows = daily_review.earnings_headsup(holdings, now=FIXED_NOW, within_days=10)
    syms = [r["symbol"] for r in rows]
    assert syms == ["NEAR"]
    assert rows[0]["days"] == 5


def test_alerts_section_none_when_no_alerts(monkeypatch):
    monkeypatch.setattr(daily_review, "list_alerts", lambda *a, **k: [])
    assert daily_review.alerts_section({}) is None


def test_alerts_section_reports_with_injected_prices(monkeypatch):
    captured = {}

    def fake_check(prices=None, db_path=None, fetch=True):
        captured["prices"] = prices
        captured["fetch"] = fetch
        return {
            "triggered": [],
            "still_active": [{"symbol": "SCHD", "direction": "above", "price": 50}],
            "expired": [],
            "errors": [],
        }

    monkeypatch.setattr(daily_review, "list_alerts", lambda *a, **k: [{"id": 1}])
    monkeypatch.setattr(daily_review, "check_alerts", fake_check)
    state = daily_review.alerts_section({"SCHD": make_df(end=36.0)})
    assert captured["prices"]["SCHD"] == 36.0
    assert captured["fetch"] is False
    assert state["still_active"]


def test_attach_exit_plans_adds_plan_to_flagged_rows():
    holdings = [{"symbol": "AAA", "shares": 10.0, "cost_basis": 50.0}]
    frames = {"AAA": long_uptrend_df(end=45.0)}

    def fixed_stop(df, **kwargs):
        out = df.copy()
        out["trailing_stop"] = 50.0
        return out

    rows = daily_review.compute_health(
        holdings, fetch_df=lambda s: frames["AAA"], stop_fn=fixed_stop
    )
    assert rows[0]["status"] in _ACTION_TEST_STATUSES
    daily_review.attach_exit_plans(rows, holdings, frames)
    assert rows[0].get("exit_plan", {}).get("stop") is not None
    assert "action" in rows[0]["exit_plan"]


_ACTION_TEST_STATUSES = ("BREACHED", "NEAR_STOP")


def test_auto_stage_trials_only_qualified_candidates(monkeypatch, tmp_path):
    staged = []

    def fake_stage(symbol, price, dollars=100.0, db_path=None, source=None, note=None):
        staged.append((symbol, source, note))
        return {"symbol": symbol, "shares": 0.9, "price": price}

    monkeypatch.setattr(daily_review, "stage_for_paper_trade", fake_stage)
    scan_state = {
        "state": "ok",
        "rows": [
            {"symbol": "AAA", "setups": ["breakout"], "metrics": {"close": 110.0},
             "plan": {"plans": [{"setup": "breakout", "zone": [109.0, 110.0], "stop": 105.0}]}},
            {"symbol": "SCHD", "setups": ["breakout_retest"], "metrics": {"close": 36.0},
             "plan": {"plans": [{"setup": "breakout_retest", "zone": [36.0, 36.2], "stop": 34.8}]}},
        ],
    }
    state = daily_review.auto_stage_trials(
        scan_state, candidate_symbols=["AAA"], db_path=tmp_path / "ledger.json"
    )
    assert state["state"] == "ok"
    assert len(staged) == 1  # SCHD is a portfolio holding -> NEVER auto-trialed
    assert staged[0][0] == "AAA"
    assert staged[0][1] == "feature_trial"
    assert "breakout" in staged[0][2]


def test_auto_stage_trials_skips_already_held(monkeypatch, tmp_path):
    monkeypatch.setattr(
        daily_review,
        "stage_for_paper_trade",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not stage")),
    )
    monkeypatch.setattr(
        daily_review,
        "load_ledger",
        lambda *a, **k: {"cash": 100.0, "positions": {"XYZ": {"shares": 1, "avg_price": 10}}, "fills": []},
    )
    scan_state = {
        "state": "ok",
        "rows": [{"symbol": "XYZ", "setups": ["breakout"], "metrics": {"close": 10.0}, "plan": {}}],
    }
    state = daily_review.auto_stage_trials(scan_state, ["XYZ"], db_path=tmp_path / "l.json")
    assert state["state"] == "none" and state["staged"] == []


def test_auto_stage_trials_off_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(
        daily_review,
        "stage_for_paper_trade",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not stage")),
    )
    state = daily_review.auto_stage_trials(
        {"state": "ok", "rows": [{"symbol": "AAA", "setups": ["breakout"], "metrics": {"close": 10}, "plan": {}}]},
        ["AAA"],
        no_trials=True,
        db_path=tmp_path / "l.json",
    )
    assert state["state"] == "off"


def test_main_reports_scan_risk_and_trials(offline, tmp_path, monkeypatch):
    monkeypatch.setattr(
        daily_review, "fetch_daily", lambda sym, *a, **k: retest_df()
    )
    rc = daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    assert rc == 0
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "CHART SETUPS" in latest
    assert "RISK DASHBOARD" in latest
    assert "heat" in latest
    assert "FEATURE TRIALS" in latest  # candidate ABC scanned with a setup
    status = (tmp_path / "STATUS.txt").read_text(encoding="utf-8")
    assert "scan=" in status and "risk=" in status and "trials=" in status


def test_main_flags_disable_sections(offline, tmp_path):
    rc = daily_review.main(
        reports_dir=tmp_path, now=FIXED_NOW, no_scan=True, no_risk=True, no_trials=True
    )
    assert rc == 0
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "CHART SETUPS" not in latest
    assert "FEATURE TRIALS" not in latest
    status = (tmp_path / "STATUS.txt").read_text(encoding="utf-8")
    assert "scan=off" in status and "risk=off" in status


def test_main_alerts_section_renders_only_when_defined(offline, tmp_path, monkeypatch):
    monkeypatch.setattr(
        daily_review,
        "list_alerts",
        lambda *a, **k: [{"id": 1, "symbol": "SCHD", "direction": "below", "price": 100}],
    )
    monkeypatch.setattr(
        daily_review,
        "check_alerts",
        lambda prices=None, db_path=None, fetch=True: {
            "triggered": [],
            "still_active": [],
            "expired": [],
            "errors": [{"symbol": "SCHD", "alert_id": 1, "error": "No injected price for 'SCHD'."}],
        },
    )
    daily_review.main(reports_dir=tmp_path, now=FIXED_NOW)
    latest = (tmp_path / "latest.txt").read_text(encoding="utf-8")
    assert "PRICE ALERTS" in latest
    assert "No injected price" in latest


def test_health_uses_shared_frames(monkeypatch):
    frames = {"AAA": make_df(end=110.0)}
    fetch_calls = []

    def fetch(sym):
        fetch_calls.append(sym)
        return None

    holdings = [{"symbol": "AAA", "shares": 1.0}]
    rows = daily_review.compute_health(holdings, fetch_df=fetch, frames=frames)
    assert rows[0]["status"] == "OK"
    assert fetch_calls == []  # frames honored, no re-fetch

    rows2 = daily_review.compute_health(
        [{"symbol": "MISSING", "shares": 1.0}], fetch_df=fetch, frames=frames
    )
    assert rows2[0]["status"] == "NO_DATA"
    assert rows2[0]["detail"] == "no price data"


def test_summarize_includes_scan_count():
    scan_state = {
        "state": "ok",
        "rows": [{"symbol": "AAA", "setups": ["breakout"]}, {"symbol": "BBB", "setups": []}],
    }
    summary = daily_review.summarize(
        "R", fake_report()["sectors"], 0, {"state": "ok", "qualified": 1}, [], scan_state=scan_state
    )
    assert summary["scan"] == "1"
    summary_off = daily_review.summarize(
        "R", fake_report()["sectors"], 0, {"state": "ok", "qualified": 1}, []
    )
    assert summary_off["scan"] == "off"
    line = daily_review.format_history_line(FIXED_NOW, summary)
    assert "scan=1" in line
    parsed = daily_review.parse_history_line(line)
    assert parsed["scan"] == "1"


