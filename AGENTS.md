# Finance Project: Agents & Rules Architecture

## Purpose
Track the US Stock Market (S&P 500 & Dow Jones) and individual stocks, perform technical and macro financial analysis, and maximize investments through quantitative models, optimization, and risk guardrails.

**Scope:** This project is portfolio-focused only. Technique-education, stage-gate ladders, and learning exercises belong in a separate workspace and are rejected here.

## Core Rules & Safety
1. **API Key Security:** Never hardcode API keys or pass them via command-line arguments (process `argv`). API keys must be read strictly from environment variables (`FRED_API_KEY`) or secure storage, and passed via environment inheritance.
2. **Rate Limit & Error Protection:** All external API responses (FRED) must be cached locally in SQLite with TTL to prevent quota exhaustion. Guard against HTTP 200 OK error payloads.
3. **Data Integrity & Validation:** Validate all fetched market data and reject malformed/missing data frames before running indicators or generating portfolio valuations.
4. **Offline Testing:** Unit tests (`pytest`) must mock all external API calls so test suites run fully offline without consuming API credits.
5. **Portfolio Safety:** Fail explicitly or emit prominent warnings rather than defaulting missing price data to zero during portfolio valuations.
6. **Concentration Caps (asymmetric):** Position-concentration guardrails treat diversified index ETFs (e.g. SCHD, SPY, SCHB, VTI, ITOT, VOO, QQQ) differently from single stocks. Defaults: single stocks cap at **25%** of projected portfolio value; diversified index ETFs cap at **90%** (`risk_guardrails.check_circuit_breakers` / `validate_position_size` via `max_position_pct` / `max_etf_position_pct` / `etf_symbols`). Never propose a buy that would exceed the applicable cap.
7. **Prediction Sandbox Firewall (`watchlist.py`):** Sandbox winner/loser predictions are a training-only tool. They are stored separately (`sandbox_predictions.json`), are never used, referenced, or imported by portfolio valuation, risk guardrails, backtests, optimization, or paper trading, and can never influence real or paper position sizing. Predictions in this stage are premature/immature and must never inform the core purpose beyond user learning. Every watchlist CLI output MUST carry a prominent banner: `[SANDBOX / TRAINING PREDICTION ONLY — NOT FINANCIAL ADVICE OR PORTFOLIO ACTION]`. Any code that lets prediction data bleed into a core function must be rejected.
8. **Paper-first feature firewall:** New analytics features prove themselves on PAPER before informing real decisions. Paper entries are tagged with an optional `source` in `paper_trading.json` (e.g. `feature_trial`); tags are metadata only and never influence sizing, valuation, or real-money guardrails. Portfolio holdings (SCHD/JPM/XLP) are NEVER auto-trialed — they appear in advisory report sections only. The standing staging path is `finance hunt --stage-paper`. Paper tickets are dropped on the adopted exit rails (episode #38) — the computable ones are audited by `finance paper-rails`, which is read-only and never touches real money.
9. **Value-conditional report rendering:** The daily briefing renders a section only when it has content (e.g., the risk dashboard only when the book has positions, the earnings heads-up only inside the 10-day window, alerts only when defined). Features are always *considered* for value but never *forced* into execution when not needed. Every new section runs in isolation — it can degrade its own output, never the OK/FAIL status of the run. **Nightly report format (user-approved 2026-11-12):** the real-book section is a per-holding table (prev→close, day %, day P&L, unrealized vs cost basis in $ and %) plus a SPY benchmark line with the out/underperformance spread, a totals line (day P&L, book value, cost, lifetime unrealized), and commentary bullets derived from the data.
10. **Pre-implementation review (advisory):** Every proposed feature, tool, technique, or stock-market mechanic runs the "Pre-implementation Review" checklist below **before** any implementation — regardless of usefulness, effectiveness, industry best-practice status, or elegance. The review is advisory: the user decides. When the recommendation is **NO**, the reason must be stated explicitly (e.g., "redundant", "no value at current portfolio scale", "philosophy mismatch", "confuses existing code").
11. **No margin (account XXXX-8023 is margin-enabled):** The broker offers a **$2,789 margin line at a 12.08% margin rate** with **$13,972 intraday margin buying power** (~2.5x account equity). Margin is a discipline hazard, not buying power: it inflates position size beyond the concentration caps, forces selling into weakness, and 12.08% borrowed against a long-run equity return is a guaranteed drag. **Never borrow.** Purchases are funded from settled cash only; `Balance Subject to Interest` must stay **$0.00**. Margin is a broker feature, not a strategy.
12. **Cash-floor hurdle (opportunity cost):** The portfolio must be expected to beat the cash alternative, or the money is losing to opportunity cost. The floor rate is stored in long-term memory as `hurdle_rate` (annual percent, currently **4.0%** — the top of the user's HYSA range) and is changed with `finance memory remember hurdle_rate <pct>`. `finance portfolio hurdle` renders the comparison in real dollars: actual dollars earned (P&L + cash dividends received) vs what the same capital would have earned at the floor over the same holding period, plus the spread and annualized rate. A symbol whose ledger purchases do not reconcile to `portfolio.json` is **excluded and reported as a warning** — never valued at zero. Judged at **12-month marks**, not per session or per month: the book is younger than 12 months, so annualized figures are noise-inflated and the first honest verdict is the 12-month mark. The comparison is advisory and on-demand — it is never a per-session grading trigger, and it must not push toward reacting to short windows.

13. **Session-close verification (fabricated-completion ban):** A final session summary may only state commit hashes, test counts, or working-tree status that were produced by commands run in that same message (`git log --oneline -3`, `git status --short`, `python -m pytest tests/ -q`), quoted exactly as returned. Never report a commit that `git log` does not show; never carry a test count across a compaction — after any compaction, re-verify before reporting, and rewrite any completion claim that fresh command output does not back. Every session ends with its work either committed or explicitly left uncommitted with the reason, and analytical conclusions are logged the same session (episode + `progress.md`) because chat summaries are not storage. A pre-commit test gate (`.githooks/pre-commit`, installed into `.git/hooks/pre-commit`) blocks any commit whose offline suite fails; `--no-verify` is the explicit override.

14. **Recovery protocol (model issues, hangs, compaction — context rehydration):** Compaction and model-availability failures are harness events — not agent-triggerable. The only stores guaranteed to survive are episodes, working memory, `progress.md`, and git (plus this file, which reloads every session). Therefore: **(a)** At every session start — and always after a model issue, hang, or compaction — rebuild from durable memory before working: pull the latest 3 episodes and all working-memory keys, read the newest `progress.md` session note, verify against fresh commands (`git log --oneline -3`, `git status --short`); reconcile contradictions **in favor of the durable record** — a memory episode always overrides lingering conversational state, and stale todos are corrected the same way. **(b)** The instant a model issue is detected mid-work (tool stalls, repeated errors, garbled output), log an emergency checkpoint episode *before anything else* — current state, last completed step, next step, pending user input; it is the only thing guaranteed to survive what comes next. **(c)** Multi-step work opens with a plan-checkpoint episode and logs a checkpoint after each completed step or decision — not only at conclusions; checkpoint episodes carry standardized metadata: `status` (in_progress/blocked/done), `next_step`, `pending_user`. **(d)** After a recovery, confirm the restored state to the user in one short paragraph before proceeding — silent internal rebuild at ordinary session starts, visible confirmation only after a detected issue or when the user asks. The how-to lives as the `session_recovery_protocol` procedure in cognitive memory. (Summary-truth requirements remain rule 13.)

15. **Shell & platform conventions (Windows):** Three command contexts exist and commands written for one silently fail in another. **(a) Durable automation is Python, invoked by absolute interpreter path** (`C:\Users\cotel\AppData\Local\Programs\Python\Python312\python.exe`) — never bare `python`/`py` in `.bat`, `.ps1`, or Task Scheduler actions (a bare name that resolves in the interactive shell can fail with `0x80070002` in the scheduler context). **(b) Windows administration lives in `scripts/*.ps1`** and runs as `-NoProfile -ExecutionPolicy Bypass -File <script>`; never build inline `powershell -Command` with shell variables from Git Bash, and never pass `/flag`-style Windows options through Git Bash without `MSYS_NO_PATHCONV=1` (MSYS rewrites them into paths). **(c) Git Bash is transport only** — the agent's shell tool and git hooks; no durable artifact may depend on it. Docs show shell-agnostic `finance ...` / `python -m finance.cli ...` commands; only environment-variable syntax is shell-specific.

## Recovery prompts (user side)

After any model issue, hang, or compaction, the user's first input should be `rehydrate`. All phrasings below route through the durable-memory rebuild (rule 14) — never through conversational context alone:

- **`rehydrate`** — full rule-14 rebuild: latest episodes + working memory + newest `progress.md` note + fresh `git log`/`git status`; reconcile (durable record wins); fix stale todos; one-paragraph state confirmation; resume from the last checkpoint's `next_step`. Safe at any time — when nothing is wrong it just confirms state.
- **"What did we do so far?" / "where are we"** — verified state report only (episodes + fresh git/pytest + pending orders). No resume assumption, no new work.
- **"continue" / "finish incomplete work" after an interruption** — routed through the same rebuild first; if durable state says the work is done, the correct reply is "verified complete — hash X, N tests," not redoing or fabricating. Then continue from the verified `next_step`.
- **"Did you get hung up?" is retired as a prompt** — hang/compaction status is part of every recovery confirmation by default.

## Pre-implementation Review (advisory)

Before building, the agent runs this checklist in the plan and gives a verdict
with rationale. Not every question applies to every proposal — weigh by feature
type (a data-fetch utility needs Ops; a new indicator needs Statistics).

### Fit
1. Does it align with the current philosophy?
2. Does it fill a real need — a gap in research or mathematical analysis?
3. Is it redundant with an existing feature?
4. Would an update to an existing feature meet the need instead?
5. Does knowing its output actually change an action (sizing, entry, exit)? Informational-only output does not grow capital.

### Scale
6. Does it account for the current portfolio size? A mechanic that matters at $500k is noise at $5k.
7. Expected value at current size: realistic dollar impact vs. build/maintain hours.

### Statistics
8. Can it be validated offline — base rate, backtest, or other math on our cached data? Narrative-only features are guesses wearing math.
9. Sample size & regime robustness: enough observations to mean anything? Does it depend on one market regime?
10. Complexity budget: complexity must earn its place. Prefer the simplest version that works; one new element per change.

### Ops
11. Frequency of use: daily, monthly, or once-ever?
12. Will it confuse the user or the existing code?
13. Data cost & reliability: does it depend on data we reliably have (cached FRED / yfinance), or premium/fragile sources?
14. Maintenance burden: API drift, parameter recalibration, regime recalibration — estimate hours/month.
15. Failure mode & blast radius: does it fail loud or silent? Does it touch real-money sizing/valuation, or is it firewalled?
16. Reversibility: can it be removed cleanly if its trial fails? (Isolation is what made the last trim cheap.)

### Behavior
17. Behavioral risk: does it encourage overtrading, monitoring addiction, or false precision?
18. Skill prerequisite: does it demand discipline we have not demonstrated yet? If yes, it belongs in the education workspace, not here.

## Modules & Architecture
- **Market Data (`stock_data.py`):** Fetches split/dividend-adjusted OHLCV from Yahoo Finance (yfinance). Primary and sole provider of market prices.
- **SQLite Cache (`cache.py`):** Generic TTL-based response cache used by FRED and newsfeed to avoid redundant network calls.
- **Market & Indicators Engine (`indicators.py`):** Calculates technical indicators (SMA, EMA, RSI, MACD, Volatility) and trend scores.
- **Portfolio Tracker & Optimizer (`portfolio.py`):** Tracks holdings, cost basis, performance, and risk metrics using modern portfolio theory.
- **Hurdle Comparison (`hurdle.py`):** Measures the book against the cash floor in real dollars (actual $ vs floor $, spread, annualized rate). Reads purchase dates and dividends from the ledger, reconciles them against `portfolio.json` (unreconciled symbols are excluded with a warning), and never values a holding at zero. `finance portfolio hurdle`.
- **ETF Wrapper Comparison (`wrappers.py`):** Read-only cross-provider sector ETF comparison (SPDR/Vanguard/Fidelity/iShares/First Trust). Ranks wrappers by cash stranded as idle money (capital efficiency vs the hurdle rate) and reports heat per $1,000 (same for every wrapper in a sector — ATR-driven), expense ratio, yield, spread, and index breadth/concentration. Never sizes a position, never mutates the ledger, never influences guardrails. `finance wrappers SECTOR`.
- **Sandbox Predictions (`watchlist.py`):** Training-only winner/loser predictions benchmarked against SPY and current prices. Strictly firewalled from all core modules.
- **Price Alerts (`alerts.py`):** User-defined above/below price alerts with expiry; evaluated on demand (`finance alert`) or in the daily report when alerts exist.
- **Insider Tracker (`insider_tracker.py`):** Company insider + congressional trade disclosures (yfinance + CapitolTrades). On-demand research (`finance insider`), not a daily-report section (slow-moving data).
- **Exit Planner & Risk Manager (`exits.py`):** Exit plans (ratcheting ATR stop via the single shared engine `risk_guardrails.atr_trailing_stop`, hard-invalidation flag, open-risk/R-multiple math) and portfolio risk (heat cap 3%, 95% VaR, concentration warnings). `finance exit` / `finance risk`.
- **Paper Exit Rails (`paper_rails.py`):** Viability audit for dark-horse paper tickets against the adopted exit rails (episode #38): Rail 1 ATR stop breach, Rail 2 pruner fast veto, Rail 5 fundamental veto, plus the Rail 6 ~90-day time-box flag. Rails 3 (sector rotation streak), 4 (quarterly gate battery) and 6's judgment calls stay manual. Read-only — never mutates the ledger or touches real money. `finance paper-rails`.
- **Earnings Analyst (`earnings.py`):** Surprise history, EPS revision trend, blackout status. `finance earnings SYMBOL`. Daily report carries only a heads-up line inside 10 days of a print.
- **CLI Interface (`cli.py`):** Unified command-line utility for quotes/analysis, portfolio tracking (incl. tax lots, dividends, drift, rebalance, hurdle comparison), macro (FRED), optimization/backtest/screening, income & expense ledger (`finance add/list/summary`), market intelligence (sector-rotation/hunt/prune/market-forecast/ingest/alert/insider/exit/risk/earnings/paper-rails/wrappers), sandbox watchlist, and memory management.
- **Daily Briefing (`scripts/daily_review.py`):** Task Scheduler entry point. Sections: macro/sectors/prune (core), dark-horse hunt, **portfolio performance** (per-holding table with prev→close, day %, day P&L, unrealized vs basis, SPY benchmark line with out/underperformance spread, totals, and data-derived commentary bullets), portfolio health (shared ATR stops + exit plans for flagged rows), risk dashboard (heat/VaR), earnings heads-up, alerts. Per-section isolation; flags `--no-hunt/--no-risk`. One shared price fetch per symbol per run. The performance section shows the last two completed daily bars (the briefing runs pre-market, so "day" = previous session).
