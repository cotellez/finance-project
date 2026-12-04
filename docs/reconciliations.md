# Broker Reconciliation Log

Append-only audit trail of reconciliations between this project's ledgers
(`finance.json`, `portfolio.json`) and the brokerage statement for account
**XXXX-8023**.

The live ledger files are gitignored by design (they are account state, not
source). This log is the durable, tracked record of what was checked, what
discrepancies were found, and what was corrected.

---

## How to reconcile (repeatable method)

1. **Pull the broker's positions table**, not just the account summary. The
   summary and the positions table can use *different day-change baselines*.
2. **Reconstruct the prior-day market value** from share counts and the
   previous session's official closes. If it matches the broker's implied
   prior-day value to the cent, the share counts and cost basis are proven
   correct and any remaining gap is a pricing/marking difference.
3. **Reconstruct the current market value** two ways — official closes and
   the broker's displayed prices. The difference identifies after-hours
   marking (the broker marks at extended-hours prints in the evening
   snapshot; the positions table's "Day Chng" then compares that mark to
   today's official close, while the summary's "Day Change" compares it to
   the previous close).
4. **Re-derive the ledger's position totals from its own entries** (share
   counts and dollar amounts per purchase). If the ledger subtotal is short
   of the broker, the gap is a purchase that was netted inside a cash or
   residual row instead of being booked as a security.
5. **Fix the ledger, never the cash balance** — when booking a previously
   netted purchase, re-derive the residual row so total cash is unchanged.
6. **Re-verify**: cash equals the broker's cash, total cost basis equals the
   broker's cost basis, and the per-position blended basis matches.

---

## 2026-11-12 — Statement as of 11/12/2026 09:48 PM ET (positions 09:57 PM ET)

### Broker snapshot

| Field | Value |
|---|---|
| Account value | $5,492.82 |
| Day change (summary) | −$9.93 (−0.18%) |
| Cash & cash investments | $33.52 |
| Market value (securities) | $5,459.30 |
| Cost basis | $5,282.99 |
| Unrealized | +$176.31 (+3.34%) |
| Settled funds | $2,789.00 |
| Intraday margin buying power | $13,972.00 |
| Margin rate / equity % | 12.08% / 100% |
| Balance subject to interest | $0.00 |

### Findings and fixes

1. **Day-change baselines differ between broker views (no error).**
   The summary's −$9.93 compares the broker's after-hours marks against the
   11/11 close; the positions table's +$4.29 compares the same marks against
   the 11/12 official close. The true session move (11/11 close → 11/12
   close) is **−$14.22 (−0.26%)**, which is what this project reports.
   After-hours added +$4.29. SPY closed −0.35%, so the book outperformed by
   0.09 pts on the session.
2. **Two SCHD shares were never booked (fixed).** The ledger's own SCHD
   purchase entries totalled 113 shares / $3,882.26 while the broker held
   115 / $3,952.32. The missing $70.06 sat inside the first ledger row's
   category string — the 08/24–09/01 cash-on-hand residual
   `(500+500−451.20−53.55−420.89−70.06)` — and was never booked as a
   security. It reconciles as **2 SCHD @ $35.03** (SCHD traded $34.70–$35.31
   in that window). The 11/02–11/05 briefing archives already showed 106
   shares (= 44 + 32 + 28 + 2), so the account count was right all along —
   only the ledger's provenance was missing.
   *Fix:* residual row recomputed to +$74.36 (SCHD purchase removed from it)
   and a new expense `Bought SCHD 2 @ 35.03` (−$70.06) added. Cash balance
   unchanged.
3. **SCHD blended basis was rounded (fixed).** `portfolio.json` carried
   $34.37; the broker's exact blend is $34.368 ($3,952.32 / 115). Corrected.
4. **The account is margin-enabled (guardrail added).** It carries a $2,789
   margin line at 12.08% and $13,972 intraday margin buying power (~2.5x
   equity). No borrowing was outstanding ($0.00 balance subject to
   interest). Recorded as house rule 11: purchases are funded from settled
   cash only and the margin line stays unused.
5. **Cash is thin.** $33.52 is 0.61% of the account — nothing is buyable
   until the next deposit lands (December slot: XLV).

### Verification after fixes

| Check | Ledger | Broker | Status |
|---|---|---|---|
| SCHD shares | 115 | 115 | ✅ |
| SCHD cost / blended | $3,952.32 / 34.3680 | $3,952.32 | ✅ |
| JPM / XLP basis | $685.20 / $645.47 | same | ✅ |
| Total cost basis | $5,282.99 | $5,282.99 | ✅ |
| Cash | $33.52 | $33.52 | ✅ |

Ledger entries now self-audit to the broker to the cent.

### Open items

- Confirm the $70.06 was SCHD and not another security (the arithmetic only
  works as 2 × $35.03 SCHD; a relabel is a one-line change).
- December deposit slot: XLV, per the each-$1,000-slot gate cadence.
