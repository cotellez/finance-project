"""Daily market intelligence briefing - local Task Scheduler entry point.

Sections run in isolation so a hunt or network failure never discards the
core macro/sector report. Outputs (UTF-8) under ``daily_reports/``:

- ``latest.txt``       full report, change alerts at top (the one file to open)
- ``STATUS.txt``       OK/FAIL + timestamp (+ error detail on failure)
- ``history.log``      one-line summaries enabling change detection
- ``archive/forecast_*`` timestamped copies (pruned after 60 days)

A best-effort Windows toast fires on core failure or action flags (stop
breached / near stop / regime or sector-leader change). Network entry
points are module-level names so tests can monkeypatch them offline.
"""

from __future__ import annotations

import logging
import math
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from finance.alerts import check_alerts, list_alerts  # noqa: E402
from finance.exits import exit_plan as build_exit_plan  # noqa: E402
from finance.exits import portfolio_risk  # noqa: E402
from finance.hunter import run_hunt, stage_for_paper_trade  # noqa: E402
from finance.memory import push_context  # noqa: E402
from finance.odds import historical_odds  # noqa: E402
from finance.paper_trading import load_ledger  # noqa: E402
from finance.portfolio import load_portfolio  # noqa: E402
from finance.pruner import load_prune_list  # noqa: E402
from finance.risk_guardrails import atr_trailing_stop  # noqa: E402
from finance.risk_guardrails import fetch_earnings_date  # noqa: E402
from finance.sector_rotation import build_sector_report  # noqa: E402
from finance.stock_data import fetch_daily  # noqa: E402
from finance.triggers import detect_setups, entry_plan  # noqa: E402

logger = logging.getLogger("daily_review")

DEFAULT_REPORTS_DIR = ROOT / "daily_reports"
ARCHIVE_SUBDIR = "archive"
RETENTION_DAYS = 60
NEAR_STOP_PCT = 0.02
HISTORY_DIFF_FIELDS = ("regime", "top", "bearish", "pruned", "scan")
_FIELD_LABELS = {
    "regime": "Regime",
    "top": "Top sector",
    "bearish": "Bearish rotation",
    "pruned": "Pruned count",
    "scan": "Setups",
}
_ACTION_STATUSES = ("BREACHED", "NEAR_STOP")

SCAN_BENCHMARK = "SPY"
SCAN_MAX_CANDIDATES = 5
EARNINGS_HEADSUP_DAYS = 10
TRIAL_DOLLARS = 100.0
TRIAL_SOURCE = "feature_trial"


# ---------------------------------------------------------------------------
# Portfolio health (ATR trailing stops)
# ---------------------------------------------------------------------------
def compute_health(
    holdings: List[Dict[str, Any]],
    fetch_df: Optional[Callable] = None,
    stop_fn: Optional[Callable] = None,
    frames: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Evaluate each holding against its ATR trailing stop.

    Statuses: OK (cushion >= 2%), NEAR_STOP (within 2% above stop),
    BREACHED (price below stop), NO_DATA (fetch/parse failure).

    ``frames`` optionally supplies pre-fetched daily frames keyed by symbol
    (shared with the scanner/risk sections so each symbol is fetched once
    per run). Symbols missing from ``frames`` are NO_DATA, never zero-valued.
    """
    fetch_df = fetch_df or fetch_daily
    stop_fn = stop_fn or atr_trailing_stop
    rows: List[Dict[str, Any]] = []
    for h in holdings:
        symbol = str(h.get("symbol", "?")).upper()
        row: Dict[str, Any] = {
            "symbol": symbol,
            "shares": h.get("shares"),
            "price": None,
            "stop": None,
            "dist_pct": None,
            "status": "NO_DATA",
            "detail": "",
        }
        try:
            df = frames.get(symbol) if frames is not None else None
            if df is None and frames is None:
                df = fetch_df(symbol)
            if df is None or df.empty:
                row["detail"] = "no price data"
                rows.append(row)
                continue
            stopped = stop_fn(df)
            stop_val = stopped["trailing_stop"].iloc[-1]
            price = float(df["adjusted_close"].iloc[-1])
            if price <= 0 or stop_val is None or math.isnan(float(stop_val)):
                row["detail"] = "stop/price unavailable"
                rows.append(row)
                continue
            stop_val = float(stop_val)
            dist = (price - stop_val) / price
            row.update(price=price, stop=stop_val, dist_pct=dist)
            if price < stop_val:
                row["status"] = "BREACHED"
            elif dist < NEAR_STOP_PCT:
                row["status"] = "NEAR_STOP"
            else:
                row["status"] = "OK"
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            row["detail"] = f"{type(e).__name__}: {e}"
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# New-skill sections (value-conditional: render only when they have content)
# ---------------------------------------------------------------------------
def fetch_frames(
    symbols: List[str],
    fetch_df: Optional[Callable] = None,
) -> Dict[str, Any]:
    """Fetch daily frames for symbols with per-symbol isolation (no re-fetch)."""
    fetch_df = fetch_df or fetch_daily
    frames: Dict[str, Any] = {}
    for sym in symbols:
        try:
            df = fetch_df(sym)
            if df is not None and not df.empty:
                frames[sym] = df
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            logger.warning("Frame fetch failed for %s: %s", sym, e)
    return frames


def scan_setups(
    holdings: List[Dict[str, Any]],
    hunt_rows: Optional[List[Dict[str, Any]]] = None,
    frames: Optional[Dict[str, Any]] = None,
    fetch_df: Optional[Callable] = None,
    include_benchmark: bool = True,
) -> Dict[str, Any]:
    """Chart scan over portfolio + benchmark + qualified hunt candidates.

    Per-symbol isolation: one bad frame never kills the scan. Symbols with
    no setup are simply absent from ``rows`` (value-conditional rendering).
    """
    hunt_rows = hunt_rows or []
    symbols: List[str] = []

    def add(sym: Any) -> None:
        s = str(sym or "").upper().strip()
        if s and s not in symbols:
            symbols.append(s)

    for h in holdings:
        add(h.get("symbol", ""))
    if include_benchmark:
        add(SCAN_BENCHMARK)
    for c in hunt_rows[:SCAN_MAX_CANDIDATES]:
        add(c.get("symbol", ""))
    if frames is None:
        frames = fetch_frames(symbols, fetch_df)

    rows: List[Dict[str, Any]] = []
    for sym in symbols:
        df = frames.get(sym)
        if df is None:
            continue
        row: Dict[str, Any] = {"symbol": sym, "setups": [], "evidence": {}, "metrics": {}, "odds": None, "plan": {}}
        try:
            setups = detect_setups(df)
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            row["error"] = f"{type(e).__name__}: {e}"
            rows.append(row)
            continue
        row["metrics"] = setups.get("metrics", {})
        row["evidence"] = setups.get("evidence", {})
        if setups.get("setups"):
            row["setups"] = setups["setups"]
            try:
                plan = entry_plan(df, setups)
                row["plan"] = plan
            except Exception as e:  # noqa: BLE001 - plan is optional
                logger.warning("Entry plan failed for %s: %s", sym, e)
            try:
                odds = historical_odds(df, horizons=(10,))
                stats = odds["odds"]["10"]
                if stats.get("sufficient"):
                    row["odds"] = (
                        f"10d n={stats['n']} win {stats['win_rate'] * 100:.0f}% "
                        f"median {stats['median'] * 100:+.2f}%"
                    )
            except Exception:  # noqa: BLE001 - odds are optional
                row["odds"] = None
        rows.append(row)
    return {"state": "ok", "rows": rows, "symbols": symbols}


def risk_dashboard(
    holdings: List[Dict[str, Any]],
    frames: Dict[str, Any],
) -> Dict[str, Any]:
    """Portfolio heat / 95% VaR / weights via exits.portfolio_risk (isolated).

    Symbols without frames are EXCLUDED and reported loudly - never valued
    at zero (house rule 5).
    """
    missing: List[str] = []
    usable: Dict[str, Any] = {}
    for h in holdings:
        sym = str(h.get("symbol", "")).upper()
        df = frames.get(sym)
        if df is None:
            if sym not in missing:
                missing.append(sym)
        else:
            usable[sym] = df
    if not usable:
        return {"state": "skip", "error": "no price data for any holding", "summary": None, "missing": missing}
    filtered = [h for h in holdings if str(h.get("symbol", "")).upper() in usable]
    try:
        summary = portfolio_risk(filtered, usable)
    except Exception as e:  # noqa: BLE001 - isolated section
        return {"state": "skip", "error": f"{type(e).__name__}: {e}", "summary": None, "missing": missing}
    summary["excluded_symbols"] = missing
    return {"state": "ok", "summary": summary, "missing": missing, "error": None}


def earnings_headsup(
    holdings: List[Dict[str, Any]],
    now: Optional[datetime] = None,
    within_days: int = EARNINGS_HEADSUP_DAYS,
) -> List[Dict[str, Any]]:
    """Holdings with an earnings print inside the window (isolated per symbol)."""
    now = now or datetime.now()
    rows: List[Dict[str, Any]] = []
    for h in holdings:
        sym = str(h.get("symbol", "")).upper()
        try:
            date_str = fetch_earnings_date(sym)
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            logger.warning("Earnings date fetch failed for %s: %s", sym, e)
            continue
        if not date_str:
            continue
        try:
            ed = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        except ValueError:
            continue
        days = (ed.date() - now.date()).days
        if 0 <= days <= within_days:
            rows.append({"symbol": sym, "date": str(date_str)[:10], "days": days})
    return rows


def alerts_section(frames: Dict[str, Any], fetch_missing: bool = False) -> Optional[Dict[str, Any]]:
    """Alert statuses vs already-fetched prices. None when no alerts defined.

    No extra network calls: alert symbols missing from the report frames are
    reported as error rows rather than fetched on the fly (quota hygiene).
    """
    try:
        if not list_alerts():
            return None
    except Exception as e:  # noqa: BLE001 - isolated section
        return {"state": "skip", "error": f"{type(e).__name__}: {e}"}
    prices: Dict[str, float] = {}
    for sym, df in frames.items():
        try:
            prices[sym] = float(df["adjusted_close"].iloc[-1])
        except Exception:  # noqa: BLE001 - per-symbol isolation
            continue
    try:
        return check_alerts(prices=prices, fetch=fetch_missing)
    except Exception as e:  # noqa: BLE001 - isolated section
        return {"state": "skip", "error": f"{type(e).__name__}: {e}"}


def attach_exit_plans(
    health_rows: List[Dict[str, Any]],
    holdings: List[Dict[str, Any]],
    frames: Dict[str, Any],
) -> None:
    """Attach a staged exit plan to flagged health rows (NEAR_STOP/BREACHED)."""
    cost_by_sym = {str(h.get("symbol", "")).upper(): h.get("cost_basis") for h in holdings}
    for row in health_rows:
        if row.get("status") not in _ACTION_STATUSES:
            continue
        sym = row["symbol"]
        df = frames.get(sym)
        shares = row.get("shares")
        cost = cost_by_sym.get(sym)
        if df is None or not shares or cost in (None, 0):
            continue
        try:
            plan = build_exit_plan(df, shares=float(shares), cost_basis=float(cost))
            row["exit_plan"] = {
                "stop": plan.get("stop"),
                "stop_breached": plan.get("stop_breached"),
                "action": plan.get("action"),
                "scale_outs": [
                    {"sell_shares": t.get("sell_shares"), "trigger": t.get("trigger")}
                    for t in plan.get("scale_outs", [])
                ],
            }
        except Exception as e:  # noqa: BLE001 - plan is optional
            logger.warning("Exit plan failed for %s: %s", sym, e)


def auto_stage_trials(
    scan_state: Dict[str, Any],
    candidate_symbols: List[str],
    no_trials: bool = False,
    db_path=None,
) -> Dict[str, Any]:
    """2A feature trials: auto-stage QUALIFIED dark horses that also show a setup.

    Scope guard (user-approved): trials fire only for symbols the hunt
    qualified this run - never for portfolio holdings, which stay advisory.
    A symbol already in the paper ledger is skipped (one trial per symbol).
    """
    if no_trials:
        return {"state": "off", "staged": [], "error": None}
    if scan_state.get("state") != "ok":
        return {"state": "skip", "staged": [], "error": "scan unavailable"}
    candidates = {str(s).upper().strip() for s in candidate_symbols}
    if not candidates:
        return {"state": "none", "staged": [], "error": None}
    try:
        ledger = load_ledger(db_path=db_path)
    except Exception as e:  # noqa: BLE001 - isolated section
        return {"state": "skip", "staged": [], "error": f"{type(e).__name__}: {e}"}
    held = set(ledger.get("positions", {}).keys())
    staged: List[Dict[str, Any]] = []
    for row in scan_state.get("rows", []):
        sym = str(row.get("symbol", "")).upper()
        setups = row.get("setups") or []
        if not setups or sym in held or sym not in candidates or row.get("error"):
            continue
        price = (row.get("metrics") or {}).get("close")
        if not price or float(price) <= 0:
            continue
        plans = (row.get("plan") or {}).get("plans") or []
        first = plans[0] if plans else {}
        zone = first.get("zone")
        note = f"{setups[0]} | zone {zone[0]:.2f}-{zone[1]:.2f} stop {first.get('stop')}" if zone else str(setups[0])
        try:
            fill = stage_for_paper_trade(
                sym,
                float(price),
                dollars=TRIAL_DOLLARS,
                db_path=db_path,
                source=TRIAL_SOURCE,
                note=note,
            )
            staged.append({"symbol": sym, "setup": setups[0], "fill": fill})
            held.add(sym)
        except Exception as e:  # noqa: BLE001 - per-symbol isolation
            staged.append({"symbol": sym, "setup": setups[0], "error": f"{type(e).__name__}: {e}"})
    return {"state": "ok" if staged else "none", "staged": staged, "error": None}


# ---------------------------------------------------------------------------
# History: one-line summaries + change detection
# ---------------------------------------------------------------------------
def summarize(
    regime_str: str,
    sectors: List[Dict[str, Any]],
    pruned_count: int,
    hunt_state: Dict[str, Any],
    health_rows: List[Dict[str, Any]],
    scan_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Build the comparable summary dict stored in history.log."""
    top = sectors[0]["symbol"] if sectors else "none"
    bearish = (
        ",".join(
            r["symbol"]
            for r in sectors
            if r.get("classification") == "Bearish Rotation"
        )
        or "none"
    )
    flags = [r for r in health_rows if r.get("status") in _ACTION_STATUSES]
    if hunt_state.get("state") == "ok":
        hunt_val = str(hunt_state.get("qualified", 0))
    else:
        hunt_val = str(hunt_state.get("state", "off"))
    if scan_state is None:
        scan_val = "off"
    elif scan_state.get("state") == "ok":
        with_setup = [r for r in scan_state.get("rows", []) if r.get("setups")]
        scan_val = str(len(with_setup))
    else:
        scan_val = str(scan_state.get("state", "off"))
    return {
        "regime": regime_str,
        "top": top,
        "bearish": bearish,
        "pruned": str(pruned_count),
        "hunt": hunt_val,
        "health": "OK" if not flags else f"{len(flags)}flag",
        "scan": scan_val,
    }


def format_history_line(ts: datetime, summary: Dict[str, str]) -> str:
    return (
        f"{ts:%Y-%m-%d %H:%M} | regime={summary['regime']} "
        f"| top={summary['top']} | bearish={summary['bearish']} "
        f"| pruned={summary['pruned']} | hunt={summary['hunt']} "
        f"| health={summary['health']} | scan={summary.get('scan', 'off')}"
    )


def parse_history_line(line: str) -> Optional[Dict[str, str]]:
    parts = [p.strip() for p in line.split(" | ")]
    if len(parts) < 2:
        return None
    out: Dict[str, str] = {"timestamp": parts[0]}
    for part in parts[1:]:
        if "=" in part:
            key, value = part.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def read_last_history(history_path: Path) -> Optional[Dict[str, str]]:
    if not history_path.exists():
        return None
    lines = [
        ln for ln in history_path.read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    if not lines:
        return None
    return parse_history_line(lines[-1])


def diff_summaries(
    prev: Dict[str, str], curr: Dict[str, str]
) -> List[Tuple[str, str, str]]:
    """Return (label, old, new) tuples for changed diffable fields."""
    changes: List[Tuple[str, str, str]] = []
    for key in HISTORY_DIFF_FIELDS:
        old, new = prev.get(key), curr.get(key)
        if old is not None and old != new:
            changes.append((_FIELD_LABELS[key], old, new))
    return changes


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------
def _fmt_pct(v: Optional[float]) -> str:
    return f"{v * 100:+.1f}%" if v is not None else "n/a"


def _fmt_money(v: Optional[float]) -> str:
    return f"${v:,.2f}" if v is not None else "-"


def format_report(
    now: datetime,
    duration_s: float,
    core_error: Optional[str],
    report: Optional[Dict[str, Any]],
    pruned: Dict[str, Any],
    hunt_state: Dict[str, Any],
    health_rows: List[Dict[str, Any]],
    changes: List[Tuple[str, str, str]],
    first_run: bool,
    scan_state: Optional[Dict[str, Any]] = None,
    risk_state: Optional[Dict[str, Any]] = None,
    earnings_rows: Optional[List[Dict[str, Any]]] = None,
    alerts_state: Optional[Dict[str, Any]] = None,
    trials_state: Optional[Dict[str, Any]] = None,
) -> str:
    lines: List[str] = []
    status = f"FAIL ({core_error})" if core_error else "OK"
    lines.append("=== DAILY MARKET BRIEFING ===")
    lines.append(f"Generated: {now:%Y-%m-%d %H:%M:%S} (local)")
    lines.append(f"Status: {status} | duration: {duration_s:.1f}s")

    hunt_label = {
        "ok": f"OK ({hunt_state.get('qualified', 0)} qualified)",
        "skip": f"SKIPPED ({hunt_state.get('error')})",
        "off": "OFF (--no-hunt)",
    }.get(hunt_state.get("state", "off"), "unknown")
    health_flags = [
        r for r in health_rows if r.get("status") in _ACTION_STATUSES
    ]
    health_label = "OK" if not health_flags else f"{len(health_flags)} action(s)"
    lines.append(f"Hunt: {hunt_label} | Health: {health_label}")
    lines.append("")

    # Change alerts (top of report)
    lines.append("!! CHANGES SINCE LAST RUN !!")
    if first_run:
        lines.append("  First run - no baseline.")
    elif changes:
        for label, old, new in changes:
            lines.append(f"  * {label}: {old} -> {new}")
    else:
        lines.append("  No material changes since last run.")
    lines.append("")

    # Portfolio health
    lines.append("!! PORTFOLIO HEALTH (ATR trailing stops) !!")
    header = (
        f"  {'Symbol':<7} {'Shares':>8} {'Price':>10} "
        f"{'ATR Stop':>10} {'Dist':>8}  Status"
    )
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    for r in health_rows:
        dist = f"{r['dist_pct'] * 100:+.1f}%" if r["dist_pct"] is not None else "-"
        status_txt = r["status"]
        if r["status"] == "NO_DATA" and r.get("detail"):
            status_txt = f"NO_DATA ({r['detail']})"
        elif r["status"] == "BREACHED":
            status_txt = "BREACHED - review exit"
        elif r["status"] == "NEAR_STOP":
            status_txt = "NEAR STOP (within 2%)"
        lines.append(
            f"  {r['symbol']:<7} {r['shares']:>8} {_fmt_money(r['price']):>10} "
            f"{_fmt_money(r['stop']):>10} {dist:>8}  {status_txt}"
        )
    if health_flags:
        lines.append(
            "  Flags: " + ", ".join(r["symbol"] for r in health_flags) + " need attention"
        )
    for r in health_flags:
        plan = r.get("exit_plan")
        if not plan:
            continue
        lines.append(f"  Exit plan {r['symbol']}: stop {plan.get('stop')}")
        if plan.get("stop_breached"):
            lines.append("    !! price below ratcheted stop - HARD INVALIDATION active")
        for t in plan.get("scale_outs", []):
            lines.append(f"    scale-out: sell {t.get('sell_shares'):g} sh at {t.get('trigger'):.2f}")
        lines.append(f"    action: {plan.get('action')}")
    lines.append("")

    if core_error:
        lines.append("=== CORE REPORT FAILED ===")
        lines.append(f"Error: {core_error}")
        lines.append("")
        lines.append(
            "Note: macro/sector sections unavailable this run; "
            "history and health sections above are still valid."
        )
        return "\n".join(lines) + "\n"

    regime = report["macro_regime"]
    details = regime.get("details") or {}
    lines.append("=== MACRO REGIME ===")
    lines.append(f"Regime: {regime.get('regime')}")
    yc = details.get("yield_curve_2s10s")
    if yc:
        lines.append(f"2s10s spread: {yc['value']:.2f}% ({yc.get('date')})")
    if "rate_tone" in details:
        lines.append(
            f"10Y tone: {details['rate_tone']} | Risk: {details.get('risk_tone')}"
        )
    if regime.get("note"):
        lines.append(f"Note: {regime['note']}")
    lines.append("")

    lines.append("=== SECTOR ROTATION (vs SPY) ===")
    header = (
        f"{'#':<3} {'ETF':<6} {'Sector':<26} {'RS 1M':>8} {'RS 3M':>8} "
        f"{'RS 6M':>8} {'Composite':>10} {'Classification':<20}"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for row in report["sectors"]:
        rs = row.get("rs") or {}
        lines.append(
            f"{row['rank']:<3} {row['symbol']:<6} {row['sector']:<26} "
            f"{_fmt_pct(rs.get('rs_1m')):>8} {_fmt_pct(rs.get('rs_3m')):>8} "
            f"{_fmt_pct(rs.get('rs_6m')):>8} "
            f"{_fmt_pct(row.get('rs_composite')):>10} "
            f"{row.get('classification', ''):<20}"
        )
    lines.append("")

    pruned_map = pruned.get("pruned", {}) if pruned else {}
    lines.append("=== PRUNED (HARD VETO) ===")
    if pruned_map:
        for sym in sorted(pruned_map):
            lines.append(f"  {sym}")
    else:
        lines.append("  No symbols currently vetoed.")
    lines.append("")

    lines.append("=== DARK HORSES (paper-trade candidates) ===")
    if hunt_state.get("state") == "ok":
        qualified = hunt_state.get("rows") or []
        lines.append(f"Qualified: {hunt_state.get('qualified', 0)}")
        for c in qualified[:5]:
            signals = ",".join(c.get("signals") or [])
            lines.append(
                f"  {c.get('symbol')} ({c.get('sector')}) signals={signals}"
            )
        if not qualified:
            lines.append("  None this run.")
    elif hunt_state.get("state") == "skip":
        lines.append(f"SKIPPED: {hunt_state.get('error')}")
    else:
        lines.append("OFF (--no-hunt).")
    lines.append("")
    lines.append(
        "[Reminder: dark-horse output is research-only - paper trading "
        "first per standing rule 2A; never auto-executed.]"
    )
    lines.append("")

    # Setups (chart scanner + entry timer + odds attachment) - only when content
    if scan_state and scan_state.get("state") == "ok":
        setup_rows = [r for r in scan_state.get("rows", []) if r.get("setups")]
        if setup_rows:
            lines.append("=== CHART SETUPS (scanner + entry timer + odds) ===")
            for row in setup_rows:
                ev = row.get("evidence", {})
                for name in row.get("setups", []):
                    lines.append(f"  {row['symbol']:<7} {name:<16} {ev.get(name, '')}")
                plans = (row.get("plan") or {}).get("plans") or []
                first = plans[0] if plans else None
                if first:
                    zone = first.get("zone")
                    lines.append(
                        f"    entry zone {zone[0]:.2f}-{zone[1]:.2f} | stop {first.get('stop')}"
                    )
                if row.get("odds"):
                    lines.append(f"    odds: {row['odds']}")
            lines.append("  (setups are conditional states, not predictions; gates govern real money)")
            lines.append("")

    # Risk dashboard (portfolio heat / VaR) - only when it has content
    if risk_state and risk_state.get("state") == "ok":
        s = risk_state["summary"]
        lines.append("=== RISK DASHBOARD ===")
        lines.append(
            f"  Book ${s['total_value']:,.2f} | heat {s['portfolio_heat_pct']:.2f}% "
            f"(cap {s['heat_cap_pct']:g}%) | 95% daily VaR {s['var95_daily'] * 100:.2f}% "
            f"= ${s['var95_daily_dollars']:,.2f}"
        )
        for p in s.get("positions", []):
            lines.append(
                f"  {p['symbol']:<7} weight {p['weight'] * 100:5.1f}% | stop {p['stop']:>9.2f} | "
                f"open risk ${p['open_risk_dollars']:,.2f} ({p['open_risk_pct']:.2f}%)"
            )
        for w in s.get("warnings", []):
            lines.append(f"  WARN: {w}")
        if risk_state.get("missing"):
            lines.append(
                "  WARN: excluded (no price data): " + ", ".join(risk_state["missing"])
            )
        lines.append("")
    elif risk_state and risk_state.get("state") == "skip":
        lines.append(f"=== RISK DASHBOARD: SKIPPED ({risk_state.get('error')}) ===")
        if risk_state.get("missing"):
            lines.append(
                "  WARN: excluded (no price data): " + ", ".join(risk_state["missing"])
            )
        lines.append("")

    # Earnings heads-up - only when a print is inside the window
    if earnings_rows:
        lines.append(f"=== EARNINGS HEADS-UP (next {EARNINGS_HEADSUP_DAYS} days) ===")
        for row in earnings_rows:
            lines.append(f"  {row['symbol']:<7} earnings {row['date']} (in {row['days']}d) - blackout rules apply")
        lines.append("")

    # Alerts - only when alerts are defined
    if alerts_state and alerts_state.get("state") != "skip":
        triggered = alerts_state.get("triggered") or []
        active = alerts_state.get("still_active") or []
        expired = alerts_state.get("expired") or []
        errors = alerts_state.get("errors") or []
        if triggered or active or expired or errors:
            lines.append("=== PRICE ALERTS ===")
            for a in triggered:
                lines.append(f"  TRIGGERED: {a['symbol']} {a['direction']} {a['price']} (now {a.get('triggered_price')})")
            for a in expired:
                lines.append(f"  EXPIRED (removed): {a['symbol']} {a['direction']} {a['price']}")
            for e in errors:
                lines.append(f"  ERROR: {e['symbol']} alert {e['alert_id']}: {e['error']}")
            if active:
                lines.append(f"  ({len(active)} alert(s) still active)")
            lines.append("")
    elif alerts_state and alerts_state.get("state") == "skip":
        lines.append(f"=== PRICE ALERTS: SKIPPED ({alerts_state.get('error')}) ===")
        lines.append("")

    # Trials - only when something was staged today
    if trials_state and trials_state.get("staged"):
        lines.append("=== FEATURE TRIALS (2A paper, auto-staged) ===")
        for t in trials_state.get("staged", []):
            fill = t.get("fill") or {}
            if t.get("error"):
                lines.append(f"  {t['symbol']}: ERROR {t['error']}")
            else:
                lines.append(
                    f"  {t['symbol']:<7} {t.get('setup')} | {fill.get('shares', '?')} sh "
                    f"@ {fill.get('price')} | tagged {TRIAL_SOURCE}"
                )
        lines.append("  (paper only - trials never inform real position sizing)")
        lines.append("")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------
def prune_archive(
    archive_dir: Path,
    retention_days: int = RETENTION_DAYS,
    now: Optional[datetime] = None,
) -> int:
    """Delete forecast_YYYY-MM-DD_HHMM.txt files older than retention."""
    now = now or datetime.now()
    cutoff = now - timedelta(days=retention_days)
    if not archive_dir.exists():
        return 0
    removed = 0
    for path in archive_dir.glob("forecast_*.txt"):
        stamp_raw = path.stem[len("forecast_"):]
        try:
            stamp = datetime.strptime(stamp_raw, "%Y-%m-%d_%H%M")
        except ValueError:
            continue
        if stamp < cutoff:
            try:
                path.unlink()
                removed += 1
            except OSError:
                logger.warning("Could not prune %s", path)
    return removed


def toast(title: str, message: str, runner: Optional[Callable] = None) -> bool:
    """Best-effort Windows balloon notification; never raises."""
    runner = runner or subprocess.run
    safe_title = title.replace("'", "''")
    safe_msg = message.replace("'", "''")
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        "$n.Visible=$true;"
        f"$n.ShowBalloonTip(6000,'{safe_title}','{safe_msg}',"
        "[System.Windows.Forms.ToolTipIcon]::Warning);"
        "Start-Sleep -Seconds 7;$n.Dispose()"
    )
    try:
        runner(
            [
                "powershell",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps,
            ],
            timeout=25,
            capture_output=True,
        )
        return True
    except Exception:  # noqa: BLE001 - toast is cosmetic
        logger.warning("Toast notification failed", exc_info=True)
        return False


def write_outputs(
    reports_dir: Path,
    now: datetime,
    report_text: str,
    status_text: str,
    history_line: str,
) -> None:
    archive_dir = reports_dir / ARCHIVE_SUBDIR
    archive_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "latest.txt").write_text(report_text, encoding="utf-8")
    (reports_dir / "STATUS.txt").write_text(status_text + "\n", encoding="utf-8")
    with (reports_dir / "history.log").open("a", encoding="utf-8") as fh:
        fh.write(history_line + "\n")
    archive_name = f"forecast_{now:%Y-%m-%d_%H%M}.txt"
    (archive_dir / archive_name).write_text(report_text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(
    reports_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
    no_hunt: bool = False,
    no_scan: bool = False,
    no_risk: bool = False,
    no_trials: bool = False,
) -> int:
    reports_dir = Path(reports_dir) if reports_dir else DEFAULT_REPORTS_DIR
    now = now or datetime.now()
    reports_dir.mkdir(parents=True, exist_ok=True)
    log_path = reports_dir / "run.log"
    logging.basicConfig(
        filename=str(log_path),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )

    t0 = time.monotonic()

    # Section A: core (macro + sectors + prune list) - failure => FAIL status
    core_error: Optional[str] = None
    report: Optional[Dict[str, Any]] = None
    pruned: Dict[str, Any] = {}
    try:
        report = build_sector_report()
        pruned = load_prune_list()
    except Exception as e:  # noqa: BLE001 - degrade, do not crash
        core_error = f"{type(e).__name__}: {e}"
        logger.exception("Core report failed")

    # Section B: hunt - isolated, never fails the run
    hunt_state: Dict[str, Any] = {
        "state": "off" if no_hunt else "skip",
        "qualified": None,
        "rows": [],
        "error": None,
    }
    if no_hunt:
        hunt_state["error"] = "--no-hunt"
    else:
        try:
            hunt = run_hunt()
            qualified = hunt.get("qualified") or []
            hunt_state = {
                "state": "ok",
                "qualified": len(qualified),
                "rows": qualified,
                "error": None,
            }
        except Exception as e:  # noqa: BLE001 - isolated
            hunt_state["state"] = "skip"
            hunt_state["error"] = f"{type(e).__name__}: {e}"
            logger.exception("Hunt failed (report continues)")

    # Section C: portfolio health - isolated
    holdings: List[Dict[str, Any]] = []
    health_error: Optional[str] = None
    try:
        holdings = load_portfolio()
    except Exception as e:  # noqa: BLE001 - isolated
        health_error = f"{type(e).__name__}: {e}"
        logger.exception("Portfolio load failed")
        holdings = [
            {
                "symbol": "-",
                "shares": "-",
                "price": None,
                "stop": None,
                "dist_pct": None,
                "status": "NO_DATA",
                "detail": f"{type(e).__name__}: {e}",
            }
        ]

    # Shared frame fetch: each symbol fetched once per run for all sections
    frame_symbols: List[str] = []
    if health_error is None:
        for h in holdings:
            sym = str(h.get("symbol", "")).upper()
            if sym and sym not in frame_symbols:
                frame_symbols.append(sym)
        if SCAN_BENCHMARK not in frame_symbols:
            frame_symbols.append(SCAN_BENCHMARK)
        for c in (hunt_state.get("rows") or [])[:SCAN_MAX_CANDIDATES]:
            sym = str(c.get("symbol", "")).upper()
            if sym and sym not in frame_symbols:
                frame_symbols.append(sym)
    frames = fetch_frames(frame_symbols)

    try:
        health_rows = compute_health(holdings, frames=frames)
        if health_rows:
            attach_exit_plans(health_rows, holdings, frames)
    except Exception as e:  # noqa: BLE001 - isolated
        logger.exception("Health section failed")
        health_rows = [
            {
                "symbol": "-",
                "shares": "-",
                "price": None,
                "stop": None,
                "dist_pct": None,
                "status": "NO_DATA",
                "detail": f"{type(e).__name__}: {e}",
            }
        ]

    # Section D: chart scanner + entry timer + odds - isolated
    if no_scan:
        scan_state: Dict[str, Any] = {"state": "off", "rows": [], "error": "--no-scan"}
    else:
        try:
            scan_state = scan_setups(holdings, hunt_rows=hunt_state.get("rows") or [], frames=frames)
        except Exception as e:  # noqa: BLE001 - isolated
            logger.exception("Scan section failed")
            scan_state = {"state": "skip", "rows": [], "error": f"{type(e).__name__}: {e}"}

    # Section E: risk dashboard (heat / VaR) - isolated
    if no_risk:
        risk_state: Dict[str, Any] = {"state": "off", "error": "--no-risk", "summary": None, "missing": []}
    else:
        try:
            risk_state = risk_dashboard(holdings, frames)
        except Exception as e:  # noqa: BLE001 - isolated
            logger.exception("Risk section failed")
            risk_state = {"state": "skip", "error": f"{type(e).__name__}: {e}", "summary": None, "missing": []}

    # Section F: earnings heads-up - isolated
    try:
        earnings_rows = earnings_headsup(holdings, now=now)
    except Exception as e:  # noqa: BLE001 - isolated
        logger.exception("Earnings headsup failed")
        earnings_rows = []

    # Section G: price alerts - isolated; None = no alerts defined (omitted)
    try:
        alerts_state = alerts_section(frames)
    except Exception as e:  # noqa: BLE001 - isolated
        logger.exception("Alerts section failed")
        alerts_state = {"state": "skip", "error": f"{type(e).__name__}: {e}"}

    # Section H: feature trials (2A) - auto-stage qualified candidates WITH setups
    candidate_symbols = [str(c.get("symbol", "")) for c in (hunt_state.get("rows") or [])]
    try:
        trials_state = auto_stage_trials(scan_state, candidate_symbols, no_trials=no_trials)
    except Exception as e:  # noqa: BLE001 - isolated
        logger.exception("Trials section failed")
        trials_state = {"state": "skip", "staged": [], "error": f"{type(e).__name__}: {e}"}

    # Summary + change detection
    if report is not None:
        regime_str = report["macro_regime"].get("regime", "Unknown")
        sectors = report.get("sectors") or []
    else:
        regime_str = "ERROR"
        sectors = []
    pruned_count = len((pruned or {}).get("pruned", {}))
    summary = summarize(
        regime_str, sectors, pruned_count, hunt_state, health_rows, scan_state=scan_state
    )

    history_path = reports_dir / "history.log"
    prev = read_last_history(history_path)
    first_run = prev is None
    changes = diff_summaries(prev, summary) if prev else []

    duration = time.monotonic() - t0
    report_text = format_report(
        now=now,
        duration_s=duration,
        core_error=core_error,
        report=report,
        pruned=pruned,
        hunt_state=hunt_state,
        health_rows=health_rows,
        changes=changes,
        first_run=first_run,
        scan_state=scan_state,
        risk_state=risk_state,
        earnings_rows=earnings_rows,
        alerts_state=alerts_state,
        trials_state=trials_state,
    )

    ts = f"{now:%Y-%m-%d %H:%M:%S}"
    if core_error:
        status_text = f"FAIL {ts} | core error: {core_error}"
    else:
        degraded = " (degraded: hunt)" if hunt_state["state"] == "skip" else ""
        scan_n = len([r for r in (scan_state.get("rows") or []) if r.get("setups")])
        trials_n = len(trials_state.get("staged") or [])
        status_text = (
            f"OK {ts} | duration={duration:.1f}s | hunt={hunt_state['state']}{degraded} "
            f"| scan={scan_state['state']}({scan_n}) "
            f"| risk={risk_state['state']} "
            f"| trials={trials_n}"
        )
    write_outputs(
        reports_dir,
        now,
        report_text,
        status_text,
        format_history_line(now, summary),
    )
    prune_archive(reports_dir / ARCHIVE_SUBDIR, RETENTION_DAYS, now)

    # Best-effort memory push so the next opencode session sees the briefing
    try:
        push_context(
            f"Daily briefing {now:%m-%d %H:%M}: macro {regime_str}, "
            f"top {summary['top']}, flags {summary['health']}"
        )
    except Exception:  # noqa: BLE001 - cosmetic
        logger.warning("push_context failed", exc_info=True)

    # Toast: FAIL or action flags / material changes
    if core_error:
        toast("Finance briefing FAILED", f"Core report error: {core_error[:150]}")
    else:
        actions: List[str] = []
        for r in health_rows:
            if r["status"] == "BREACHED":
                actions.append(f"{r['symbol']} STOP BREACHED")
            elif r["status"] == "NEAR_STOP":
                actions.append(f"{r['symbol']} near ATR stop")
        for label, old, new in changes:
            actions.append(f"{label}: {old} -> {new}")
        if actions:
            toast("Finance briefing - action needed", "; ".join(actions)[:180])

    return 1 if core_error else 0


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(
        main(
            no_hunt="--no-hunt" in args,
            no_scan="--no-scan" in args,
            no_risk="--no-risk" in args,
            no_trials="--no-trials" in args,
        )
    )