"""Deterministic purpose tags + actionability post-filter.

Purpose tags classify WHAT a candidate is for (value / wealth / safety)
using hard numeric thresholds - never narrative judgment. An asset earns
a tag only when every number in the rule is present and clears it; missing
data never earns a tag (fail-closed).

Tag rules (documented thresholds - change them HERE, nowhere else):

========  ==================================================================
tag       rule
========  ==================================================================
value     trailing P/E <= 15.0  AND  dividend yield >= 2.5%
safety    beta <= 0.80          AND  dividend yield >= 2.0%
wealth    earnings growth >= 10%  AND  ROE >= 15%  AND  PEG <= 1.5
========  ==================================================================

- Multiple tags may apply (e.g. a cheap, stable dividend payer is both
  ``value`` and ``safety``).
- ``dividendYield`` is normalized: yfinance has served both ``0.032``
  and ``3.2`` across versions, so any value > 1 is treated as percent.
- An asset with NO tag is never presented in the briefing (post-filter),
  but it is retained in data and shown with ``--verbose`` - it may become
  actionable later.

Actionability = has >= 1 tag AND expected return > cash hurdle rate.
The expected-return input is a trailing-CAGR proxy supplied by the caller
(hunter gate / screener); the hurdle rate is the stored cash floor
(``hurdle_rate`` in long-term memory, annual percent, default 4.0%).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from finance.logging_setup import get_logger

logger = get_logger(__name__)

# --- Tag thresholds (single source of truth) ---
VALUE_MAX_PE = 15.0
VALUE_MIN_YIELD_PCT = 2.5
SAFETY_MAX_BETA = 0.80
SAFETY_MIN_YIELD_PCT = 2.0
WEALTH_MIN_GROWTH = 0.10
WEALTH_MIN_ROE = 0.15
WEALTH_MAX_PEG = 1.5
# A decimal reading above this is not a plausible dividend yield, so a
# sub-1 input like 0.5 must already be percent (0.5%), not 50%.
MAX_PLAUSIBLE_YIELD_PCT = 25.0

DEFAULT_HURDLE_RATE = 4.0  # annual percent; matches the standing cash floor

ALL_TAGS = ("value", "wealth", "safety")


def _num(value: Any) -> Optional[float]:
    """Coerce to a finite float; None for missing/garbage (fail-closed)."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def normalize_yield_pct(value: Any) -> Optional[float]:
    """Dividend yield as a percent regardless of yfinance's unit drift.

    - ``> 1`` is always percent (``3.2`` -> 3.2%).
    - ``<= 1`` is a decimal fraction (``0.032`` -> 3.2%) UNLESS that would
      imply an implausible yield above ``MAX_PLAUSIBLE_YIELD_PCT``; then
      the input is already percent (``0.5`` -> 0.5%, never 50%).

    The ambiguous sub-1% case fails closed: it cannot gift a safety/value
    tag from a fabricated 50% yield.
    """
    v = _num(value)
    if v is None or v < 0:
        return None
    if v > 1.0:
        return v
    as_decimal = v * 100.0
    return v if as_decimal > MAX_PLAUSIBLE_YIELD_PCT else as_decimal


def tag_asset(info: Optional[Dict[str, Any]]) -> List[str]:
    """Classify an asset into purpose tags from fundamental fields.

    Returns a (possibly empty) list; empty means "not presented".
    Never raises - malformed fundamentals simply earn no tag.
    """
    if not info:
        return []
    tags: List[str] = []

    pe = _num(info.get("trailingPE"))
    if pe is None:
        pe = _num(info.get("forwardPE"))
    yield_pct = normalize_yield_pct(info.get("dividendYield"))
    beta = _num(info.get("beta"))
    growth = _num(info.get("earningsGrowth"))
    if growth is None:
        growth = _num(info.get("earningsQuarterlyGrowth"))
    roe = _num(info.get("returnOnEquity"))
    if roe is not None and abs(roe) > 1.5:  # yfinance serves 15 meaning 15%
        roe = roe / 100.0
    peg = _num(info.get("pegRatio"))

    if pe is not None and yield_pct is not None:
        if pe <= VALUE_MAX_PE and yield_pct >= VALUE_MIN_YIELD_PCT:
            tags.append("value")
    if beta is not None and yield_pct is not None:
        if beta <= SAFETY_MAX_BETA and yield_pct >= SAFETY_MIN_YIELD_PCT:
            tags.append("safety")
    if (
        growth is not None
        and roe is not None
        and peg is not None
        and growth >= WEALTH_MIN_GROWTH
        and roe >= WEALTH_MIN_ROE
        and 0 < peg <= WEALTH_MAX_PEG
    ):
        tags.append("wealth")

    # Stable display order regardless of evaluation order.
    return [t for t in ALL_TAGS if t in tags]


def get_hurdle_rate(default: float = DEFAULT_HURDLE_RATE, db_path=None) -> float:
    """Cash-floor hurdle rate (annual percent) from long-term memory.

    Falls back to ``default`` when unset/unreadable - the briefing must
    never fail on a memory read. Parsing mirrors
    ``cli._read_hurdle_rate`` (``"4.0"`` or ``"4.0%"`` -> 4.0).
    """
    try:
        from finance.memory import recall

        kwargs = {"db_path": db_path} if db_path is not None else {}
        raw = recall("hurdle_rate", **kwargs)
        if raw is None or str(raw).strip() == "":
            return float(default)
        rate = float(str(raw).strip().rstrip("%"))
        if rate <= 0 or rate > 100:
            logger.warning("Stored hurdle_rate %r out of range; using %g%%.", raw, default)
            return float(default)
        return rate
    except Exception as e:  # noqa: BLE001 - degrade to the documented floor
        logger.warning("Hurdle rate unavailable (%s); using %g%%.", e, default)
        return float(default)


def assess_actionability(
    tags: List[str],
    expected_return_pct: Optional[float],
    hurdle_rate: float,
) -> Dict[str, Any]:
    """Post-filter verdict: is this candidate worth presenting?

    ``expected_return_pct`` is annual percent from the caller's full-history
    CAGR. A 6-month annualized return is not a valid hurdle input - it
    squares a short-window move into false precision. Reasons are
    machine-readable so ``--verbose`` can show exactly why a candidate
    is held.
    """
    reasons: List[str] = []
    if not tags:
        reasons.append("no_purpose_tag")
    if expected_return_pct is None:
        reasons.append("expected_return_unavailable")
    elif expected_return_pct <= hurdle_rate:
        reasons.append(f"below_hurdle_{hurdle_rate:g}pct")
    return {
        "actionable": not reasons,
        "reasons": reasons,
        "tags": list(tags or []),
        "expected_return_pct": expected_return_pct,
        "hurdle_rate": hurdle_rate,
    }
