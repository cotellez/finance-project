# Monthly Deployment Checklist

> **Purpose:** a 5-minute pre-deployment decision pass. It turns the macro/holding markers into actions (deploy / hold cash / split / no-add) instead of headline-watching.
>
> **Report generated:** 2026-12-09  
> **Cadence:** at least once per month, **and** before any money-moving action (adding capital whenever it lands, selling, or redeploying ahead of schedule). Never a daily habit. The nightly forecast already runs daily; this is the monthly/trigger decision layer.

## Ground rules (fixed; do not bend per session)
- [ ] Settled cash only. `Balance Subject to Interest` stays **$0.00** (no margin, rule 11).
- [ ] Hurdle is the cash floor (**4.0%/yr** unless your HYSA actually changed) — judged at the **12-month mark**, not per month (rule 12).
- [ ] Concentration caps: single stock **25%**, diversified index ETF **90%** (rule 6).
- [ ] Heat cap **3%** of portfolio (open risk to stops). Stops ratchet **up only**; hard invalidation = **daily close below the 3×ATR stop**.
- [ ] No order or ledger write without explicit confirmation. Log fills at the actual fill price/date.

## 1) Regime read (macro — state, not a calendar prediction)
_Record values; only act if a trigger fires._

| Marker | Where | Current / note | Trigger that changes posture |
|---|---|---|---|
| 2s10s yield curve | `python -m finance.cli macro` / FRED `T10Y2Y` |  | **< 0** = inverted/restrictive (risk-off) · **0–0.25** = flat/late-cycle (cautious) · **> 0.25** = positive (expansion). |
| 10Y yield (level + direction) | FRED `DGS10` |  | Sustained move that pressures dividend names (>~5.25%) or relieves them (<~4.5%). Trend, not a day. |
| Fed path / your HYSA | FOMC statement/dot plot; your bank |  | Update `hurdle_rate` **only** if your HYSA floor actually changed (`python -m finance.cli memory remember hurdle_rate <pct>`). Ignore headline noise. |
| Inflation (CPI/PCE) | CPI/PCE release |  | Re-acceleration that forces "higher for longer" = headwind for dividend multiples / risk assets. |
| Labor (unemployment, claims) | FRED `UNRATE` / weekly claims |  | Trend up (e.g. >~4.3–4.5%) = recession risk building; favors defensives. |
| Credit stress (optional) | HY OAS / financials |  | Spreads widening fast = risk-off transmission (the 2008-style channel). |

**Regime label today:** ____________________  (defensive / neutral / risk-on)

## 2) Portfolio health (actionable rails)
| Check | Command / source | Status / action |
|---|---|---|
| Stop distance per holding (no-add if tight / at stop) | `python -m finance.cli exit <SYM> --shares N --cost C` |  |
| Any daily close below a stop? (hard invalidation) | daily report / price |  |
| Concentration / cap room | `python -m finance.cli portfolio list` (then weights) |  |
| Open risk within 3% heat cap | `python -m finance.cli risk` |  |
| Pending orders still intended? (no chasing / no blind bump) | broker |  |

## 3) Holding-specific (monthly tactical only)
| Holding | Next known event / thing to watch | Action note |
|---|---|---|
| SCHD | dividend/distribution; top-holding concentration |  |
| XLP | distribution; defensive ballast role |  |
| FHLC | concentration (health mega-caps); distribution |  |
| DUK | next earnings **2027-02-09**; rate case / load growth / payout; 3.3% yield |  |
| (other) |  |  |

## 4) Candidate / deployment decision (this contribution)
- [ ] Amount deploying now: $________ (settled cash). Remaining dry powder: $________
- [ ] Regime supports this add? (flat/late-cycle → favor defensives; don't force a buy.)
- [ ] Candidate clears the gate (beats hurdle on a 12-mo view, not a 6-mo projection) and is not in blackout.
- [ ] Size keeps single < 25% / ETF < 90% and book heat < 3%.
- [ ] Price/limit set; not chasing a fill. GTC caveat understood (a resting buy limit can fill on a gap-down).

**Decision:** `DEPLOY` / `SPLIT` / `HOLD CASH` / `SELL (per stop/plan)` / `NO-ADD`  
**Ticker / size / limit:** ____________________  
**Reason (one line):** ____________________

## 5) Record
- [ ] Log the decision (and any fill, at actual price/date) the same day.
- [ ] If this was a triggered (not monthly) pass, note the trigger: ____________________

---
*Markers are conditions, not trades. A headline matters only if it moves the curve/10Y/floor, recession risk to holdings, an exit rail, or the next deployment. "Next year's sector winner" is near coin-flip — use regime state, not a calendar prediction (see progress 2026-12-04 sector-rotation note).*