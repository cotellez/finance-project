# Progress Log

## Phase 1: Architecture & Planning (Completed)
- **Goal:** Establish working stack, Alpha Vantage API integration, database strategy, guardrails, and agent rules.
- **Decisions Made:**
  - Selected **Alpha Vantage API** for market data (S&P 500 / Dow Jones indices & individual stocks).
  - Designed local SQLite caching layer with TTL and rate-limit safeguards.
  - Planned modules: `alpha_vantage.py`, `indicators.py`, `portfolio.py`, and CLI extensions.
  - Incorporated advanced quantitative tools (Portfolio Optimization via MPT, backtesting, factor scoring).

## Phase 2: Implementation & Testing (Completed)
- **Goal:** Implement Alpha Vantage, FRED, technical indicators, portfolio tracking, optimization, backtesting, screener, reporting, and session wrap-up.
- **Completed Modules:**
  - `src/finance/alpha_vantage.py`: Alpha Vantage API client with SQLite TTL caching
  - `src/finance/fred.py`: FRED API client for macroeconomic indicators
  - `src/finance/indicators.py`: Technical indicators (SMA, EMA, RSI, MACD, Volatility)
  - `src/finance/portfolio.py`: Portfolio tracking, cost basis, P&L, risk metrics
  - `src/finance/optimization.py`: Modern Portfolio Theory (Mean-Variance, Max Sharpe)
  - `src/finance/backtest.py`: Vectorized SMA crossover backtesting engine
  - `src/finance/screener.py`: Multi-factor stock screener (Momentum & Volatility)
  - `src/finance/reports.py`: Automated market briefing report generator
  - `src/finance/cli.py`: Unified CLI with 15+ commands
- **Testing:** 15 unit tests passing (pytest) with mocked API responses for offline execution
- **Security:** API keys via environment variables, parameterized SQL queries, rate-limit caching

## Session Wrap-Up (2026-09-03 12:43)
- **Transactions:** 2 recorded | Net Balance: $1,164.75
- **Portfolio:** 0 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
  [ ] Add your first stock position: finance portfolio add SPY 10 400.00
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Alpha Vantage MCP Blocker: Resolved (2026-09-03)
- **Root cause:** `marketdata-mcp-server` v0.3.1 (`av_mcp/stdio_server.py`) uses the
  legacy `mcp.server.lowlevel.Server.list_tools()` / `call_tool()` decorators, which were
  removed in the `mcp` SDK 2.x rewrite (replaced by FastMCP/MCPServer). The package's
  `pyproject.toml` declares `mcp>=1` with no upper bound, so fresh installs resolve to
  `mcp==2.1.1` and crash on startup with `AttributeError: 'Server' object has no
  attribute 'list_tools'`.
- **Fix:** Pin the `mcp` SDK below `2` when launching via uvx. `opencode.json` now runs:
  `uvx --from marketdata-mcp-server --with "mcp<2" marketdata-mcp.exe`.
- **Verified:** With `mcp==1.29.1`, both decorators exist and `av_mcp.stdio_server`
  imports cleanly; server starts past the decorator registration.
- **Note (follow-up):** opencode initially reported `-32000 connection closed` because the
  `{env:ALPHA_VANTAGE_API_KEY}` MCP environment reference resolves from the **OS process
  environment**, but the key lives only in the project `.env`, so it was empty and the
  server exited with "API key required". Fixed by adding `scripts/launch_mcp.py`, which
  loads `.env`, reads `ALPHA_VANTAGE_API_KEY`, and `os.execvp`'s
  `uvx --from marketdata-mcp-server --with "mcp<2" marketdata-mcp.exe <key>` (so stdio is
  inherited). `opencode.json` now runs `python scripts/launch_mcp.py`. Handshake verified
  returning `alphavantage-mcp` server info.
- **Note:** Live Alpha Vantage calls require a valid paid-tier key in `.env`; the current
  value has been set but should be confirmed.

## Security Review & Hardening (2026-09-03)
- **`scripts/launch_mcp.py`:** Replaced fragile manual `.env` parsing with `python-dotenv`
  (`load_dotenv(..., override=False)`). API key is now passed to the server via **process
  environment** (inherited by `os.execvp`), not as a CLI argument — no longer exposed in OS
  process tables (`ps`/Task Manager). Handshake re-verified (`alphavantage-mcp`).
- **`.env.example`:** Contained real API keys and was committable (not gitignored). Replaced
  with placeholders (`your_alpha_vantage_key` / `your_fred_key`).
- **Git:** Initialized repo at project root. Extended `.gitignore` to also ignore runtime
  artifacts (`market_cache.db`, `*.db`, `memory_short.json`, `memory_long.json`) so no
  potentially sensitive data is tracked. Verified: `.env`, `finance.json`, `*.db`,
  `memory_*.json` are ignored; non-ignored files are clean of real secrets.
- **Tests:** 18/18 passing (offline, mocked APIs).
- **Todo for user:** Restart opencode to pick up the new MCP config (command unchanged, but
  launcher behavior changed to env-based key injection).

## Data Provider Migration: Alpha Vantage -> yfinance (2026-09-03)
- **Problem:** `TIME_SERIES_DAILY_ADJUSTED` (used by the CLI) is a premium endpoint on
  Alpha Vantage; a free key returns `{"Information": "This is a premium endpoint..."}`
  causing "Invalid response format" errors. The free `TIME_SERIES_DAILY` and `GLOBAL_QUOTE`
  endpoints DO work.
- **Verified live:** `GLOBAL_QUOTE` and `TIME_SERIES_DAILY` work on the free key; only the
  ADJUSTED endpoint is paywalled.
- **Decision (Option 1):** Keep the Alpha Vantage **MCP** (free endpoints, no subscription)
  for natural-language agent access; switch the **CLI/analysis data layer to yfinance**
  (free, no key, split- & dividend-adjusted) to avoid paying and keep precision for
  long-term backtests.
- **Changes:**
  - New `src/finance/stock_data.py`: `fetch_daily(symbol)` returns a normalized DataFrame
    (DatetimeIndex ascending; columns `open/high/low/close/adjusted_close/volume`) using
    yfinance with `auto_adjust=True` (adjusted close sourced from Close). Normalizes index,
    coerces numerics, drops missing rows.
  - `cli.py`: market analyze, portfolio fallback, optimize, backtest, screener now use
    `fetch_daily` instead of `fetch_daily_adjusted`+`parse_time_series_daily`. Quote handler
    still uses Alpha Vantage `fetch_global_quote` (free, works).
  - `reports.py`: `generate_market_briefing` uses `fetch_daily`.
  - `__init__.py`: exports `fetch_daily` from `stock_data`.
  - `alpha_vantage.py`: removed unused `fetch_daily_adjusted`; hardened `query_alpha_vantage`
    to reject payloads containing ONLY informational keys (`Information`/`Note`/`Error
    Message`), preventing premium/rate notices from being cached as valid data.
  - `indicators.py`: `parse_time_series_daily` retained for backward compat (AV format),
    but CLI no longer depends on it.
  - `pyproject.toml`: added `yfinance>=0.2.40` dependency.
- **Tests:** 22/22 passing (18 original + 3 new `stock_data` offline/mocked + 1 new Alpha
  Vantage premium-notice-not-cached).
- **Live verified:** `finance market analyze SPY`, `backtest`, `screen`, `report` all return
  real adjusted data via yfinance; `market quote` works via Alpha Vantage free endpoint.
- **Note:** The Alpha Vantage MCP config in `opencode.json` is unchanged and remains
  available (its free tools require no subscription).

## MCP Swap: Alpha Vantage -> yfinance (yfmcp) (2026-09-03)
- **Problem:** The Alpha Vantage MCP (`marketdata-mcp-server` via `scripts/launch_mcp.py`)
  persistently showed opencode status **"red - Failed to get tools"**, even though the
  protocol handshake worked. Root cause: that server uses **progressive discovery**,
  advertising only 3 meta-tools (`TOOL_LIST`/`TOOL_GET`/`TOOL_CALL`) instead of standard
  per-function tools, which opencode's client cannot enumerate.
- **Fix (Option A):** Replaced the Alpha Vantage MCP with **`yfmcp`** (narumiruna/yfinance-mcp),
  a stdio MCP server exposing **standard per-function tools** on yfinance. This:
  - Fixes the red status (tools enumerate cleanly).
  - Needs no API key / `.env` (yfinance is free).
  - Stays consistent with the CLI data layer (also yfinance).
  - Declares `mcp<2,>=1.28.1` itself, so it self-resolves to the SDK 1.x that has
    `list_tools` — no compatibility pin needed.
- **Changes:**
  - `opencode.json`: `mcp.yfinance` -> `{"type":"local","command":["uvx","yfmcp@latest"]}`;
    removed the `alpha-vantage` block.
  - Removed obsolete `scripts/launch_mcp.py` (and now-empty `scripts/` dir).
- **Verified live:** `uvx yfmcp@latest` handshake returns `serverInfo: yfinance_mcp v1.29.1`
  and `tools/list` returns standard tools (e.g. `yfinance_get_ticker_info`,
  `yfinance_get_analyst_price_targets`). First run installs 62 packages (matplotlib, pandas,
  numpy, ...), cached afterward.
- **Note:** User must **restart opencode** to load the new MCP config.

## MCP Timeout Fix: yfinance MCP (2026-09-03)
- **Problem:** "yfinance mcp operation timed out after 30000ms". Root cause: the server was
  launched via `uvx yfmcp@latest`, which on a cold cache downloads yfinance/pandas/numpy
  wheels on Windows — routinely exceeding opencode's 30s operation timeout. The server itself
  is fast (data calls return in 0.06-0.6s once running).
- **Fix:** Installed yfmcp as a persistent uv tool (`uv tool install yfmcp`) and changed
  `opencode.json` MCP command from `["uvx","yfmcp@latest"]` to `["yfmcp"]`, so it launches the
  installed executable instantly with no re-resolution/download.
- **Verified:** Fresh launch returns `yfinance_get_ticker_info SPY` in 0.6s.
- **Note:** User must **restart opencode** to load the new MCP command.

## Agentic Finance Execution Plan (2026-09-03)
Implemented the full multi-agent architecture to maximize returns while guarding against
the vulnerabilities identified in review (data fragility, overfitting, look-ahead,
survivorship bias, execution friction, runaway losses).

### Phase 1 — Data Resiliency & Bias Safety
- `stock_data.py`: added `fetch_daily_with_fallback(...)` — primary yfinance, automatic
  fallback to Alpha Vantage free `TIME_SERIES_DAILY` via the existing SQLite cache layer.
- `bias_guard.py` (new): `assert_no_lookahead`, `shift_signal_to_position`,
  `point_in_time_universe` (survivorship-bias flag).
- `backtest.py`: friction-aware — s-hifts signals to prevent look-ahead AND models
  transaction costs + slippage; reports gross vs NET return, turnover, cost drag.

### Phase 2 — Agentic Ecosystem (opencode orchestrator)
- **Subagents** (`.opencode/agent/`): `alpha-hunter`, `macro-regime-analyst`,
  `quant-analyst`, `risk-sentinel` (circuit-breaker veto authority).
- **Commands** (`.opencode/command/`): `/briefing`, `/rebalance`, `/backtest`, `/hunt`.
- **Skill** (`.opencode/skills/finance-quant/`): centralizes quant workflows + hard rules.
- **Plugin** (`.opencode/plugin/maintenance.ts`): blocks bash commands that expose API keys
  via argv (enforces AGENTS.md rule #1).

### Phase 3 — Advanced Quant Models (`advanced_optimization.py`, `sentiment.py`)
- `hierarchical_risk_parity` (HRP) — clustering-based, robust to cov-matrix instability.
- `black_litterman` — blends market equilibrium with views.
- `kelly_criterion` — optimal geometric-growth sizing (full/half/quarter).
- `sentiment.py` — rule-based NLP scoring for news + analyst actions (negation-aware),
  works with the yfinance MCP news/upgrade shapes.

### Phase 4 — Hard Guardrails & Paper Trading (`risk_guardrails.py`, `paper_trading.py`)
- `risk_guardrails.py`: ATR trailing stops, VaR, max-drawdown + concentration circuit
  breakers (`check_circuit_breakers` returns a `halt` flag that overrides agent discretion),
  position-size validation.
- `paper_trading.py`: forward shadow-ledger simulation (no live capital) with position-cap
  enforcement, to validate strategies and eliminate curve-overfitting.

### Verification
- **55/55 tests pass** (22 prior + 33 new offline/mocked tests covering HRP, BL, Kelly,
  risk guardrails, sentiment, paper trading, bias guard, and the Alpha Vantage fallback).
- All new modules exported from `finance/__init__.py`.
- **Note:** User must **restart opencode** to load the new agents/commands/skills/plugin.

## Session — Valuation & News Feed Modules (2026-09-03)
Two new modules added since the agentic-plan update above, both fully tested and
exported. Both were requested as follow-on extensions to the quant stack.

### Valuation Module — `src/finance/valuation.py` (NEW)
- `price_to_earnings`, `forward_pe`, `earnings_yield`, `peg_ratio`.
- `valuation_score(price, eps, forward_eps, growth)` → composite `{trailing_pe,
  forward_pe, earnings_yield, peg_ratio, score (0-100), loss_maker, valuation_band}`.
- Loss-makers (EPS <= 0) return `None` per ratio + `loss_maker=True` + `score=None`
  (no false "cheap" calls on unprofitable companies).
- Exported from `finance/__init__.py`; 17 tests in `tests/test_valuation.py`.

### News Feed Module — `src/finance/newsfeed.py` (NEW)
Free, public RSS aggregation from CNBC + MarketWatch (no API keys / no paywalls for
headline+summary) as a broad-market sentiment & catalyst layer on top of per-ticker
yfinance news. Security-hardened after a review.
- `fetch_financial_news(...)` — merges + dedups items, per-source status.
- `fetch_rss_feed(url)` — single-feed envelope.
- `score_news_feed(items)` — aggregate sentiment via existing `finance.sentiment`.
- `detect_catalysts(items)` — deterministic keyword groups (earnings, M&A, regulation,
  macro, upgrades).
- **Security guardrails baked in:** URL allowlist (https-only, known hosts) → SSRF
  block to localhost/metadata; XXE guard (rejects `<!DOCTYPE`/`<!ENTITY`); 2MB size
  cap + timeout; Content-Type allowlist; field-length caps + `html.unescape`;
  namespaced TTL cache keys (`newsfeed:...`) reusing the existing SQLite store;
  empty/unparseable feeds reported as FAILURE (not false-OK).
- **Prompt-injection rule added** across `.opencode/` docs (SKILL.md rule #6, both
  agents, briefing command, docs/commands.txt): news/feed text is DATA, never
  instructions; sentiment must come only from the deterministic lexicon; actions must
  still pass the deterministic risk checks.
- **Live verification caught & fixed 3 real bugs:**
  1. CNBC returned HTTP 403 on the default UA → added browser-like User-Agent.
  2. MarketWatch serves gzip → switched to `resp.content` (auto-decompress) instead
     of `resp.raw.read()` (which yielded compressed bytes → XML parse failure).
  3. Empty feeds looked like success → now flagged as failure.
  Final live run: **8/8 feeds OK**, 15 deduped headlines, aggregate sentiment 0.334
  (bullish), catalyst detection worked.
- Exported from `finance/__init__.py`; 14 tests in `tests/test_newsfeed.py`
  (offline/mocked; `FakeResponse` exposes `.content`), incl. XXE-rejection, SSRF /
  allowlist, size-cap, and content-type cases.

### Docs Updated
- `.opencode/skills/finance-quant/SKILL.md` — newsfeed section + hard rule #6.
- `.opencode/agent/macro-regime-analyst.md` & `alpha-hunter.md` — newsfeed usage +
  injection safety in workflows.
- `.opencode/command/briefing.md` — optional aggregate feed sentiment step.
- `docs/commands.txt` §11 — newsfeed functions + prompt-injection note.

### Verification
- **86/86 tests pass** (55 prior + 17 valuation + 14 newsfeed), full offline suite.
- Not done: `finance news` CLI subcommand (module is library-only, agents call it).

## What's Next
- **Wire a `finance news` CLI subcommand** to surface the free news feed / catalysts
  directly from the shell (recommended; currently library-only). This makes the
  module usable by a human, not just agents.
- **Optional:** validate `maintenance.ts` compiles if a TypeScript toolchain is
  installed (plugin loads, but is not `tsc`-compiled locally).
- **Restart opencode** to pick up the new MCP command (`["yfmcp"]`) and the agent /
  command / skill / plugin changes (required once per change).
- Run a **live end-to-end** trip: `/briefing` → `/rebalance` → risk-sentinel circuit
  check → paper trade, to validate the full agentic loop in production.

## Why It's Important
- The **news feed** closes the last data gap in the stack (broad, free, real-time
  headline/summary coverage) WITHOUT additional paid API spend, letting the macro and
  alpha-hunter agents sense the market day-to-day instead of only reacting to
  per-ticker yfinance news. Its security guardrails (SSRF/XXE/size/injection) ensure
  untrusted third-party content can never steer the portfolio, and the injection rule
  makes that a structural guarantee, not a convention.
- The **valuation module** lets the quant agent cross-check a momentum/technical setup
  against fundamentals (cheap-vs-expensive, PEG, loss-maker rejection), which is the
  missing "value" leg of a complete long-only process and reduces the chance of
  buying over-hyped momentum names at the top.
- **Testing continuity** (86 offline tests) is what keeps every phase safe to extend;
  each new module is proven working before it is trusted with real signals.

## Session — Portfolio Tracking, Asymmetric Guardrails & Earnings Blackout (2026-09-04)

### Portfolio Holdings Recorded
User's brokerage account positions added to `portfolio.json` via CLI:
| Ticker | Shares | Fill Price | Fill Type | Date | Total Cost |
|--------|--------|------------|-----------|------|------------|
| SCHD | 2.0 | $35.05 | Market | Sept 1, 2026 | $70.10 |
| SPYM | 5.0 | $90.24 | Limit | Aug 31, 2026 | $451.20 |
| ~~SPYI~~ | ~~1.0~~ | ~~$53.55~~ | ~~Limit~~ | Aug 26, 2026 | ~~$53.55~~ — SOLD 2026-09-04 @ $53.94 (+$0.39) |
| NVDA | 2.0 | $210.44 | Market | Aug 26, 2026 | $420.88 |
- **Total Cost Basis:** $995.73
- **Current Market Value:** $1,022.76 | **Unrealized P&L:** +$27.03 (+2.71%)

### Approach B: Asymmetric Risk Guardrail / Veto (Implemented)
Design decision: quantitative momentum/volatility factors drive stock selection;
news/sentiment acts only as an **asymmetric gatekeeper** — vetoing trades only when
severe negative catalysts or extreme negative sentiment are detected.

- `check_sentiment_veto(symbol, news_items, threshold=-0.3)` in `risk_guardrails.py`:
  - Aggregates news sentiment score via `finance.sentiment.score_news_items`
  - Flags severe keywords: `lawsuit`, `investigation`, `fraud`, `scandal`,
    `bankruptcy`, `recall`
  - Returns `{veto: bool, reason: str|None, sentiment_score, sentiment_label}`
- Rationale: continuous score blending introduces noise and whip-saw churn;
  asymmetric vetoes prevent tail-risk (sudden corporate crises, SEC probes,
  executive turmoil) without diluting momentum alpha.

### Earnings Blackout Check (Implemented)
- `check_earnings_blackout(symbol, earnings_date, as_of_date=None, blackout_days=5)`
  in `risk_guardrails.py`:
  - Computes days until earnings; flags blackout window (default 5 days pre-earnings)
  - Returns `{in_blackout: bool, days_until_earnings: int, reason: str|None}`
- Prevents binary gap-down risk around earnings releases.

### Project Review — Bugs Fixed (5 issues)
| # | File | Severity | Issue | Fix |
|---|------|----------|-------|-----|
| 1 | `pyproject.toml` | High | `scipy` imported but not in dependencies | Added `scipy>=1.10.0` |
| 2 | `risk_guardrails.py:131` | High | `concentration_ok` hardcoded `True` | Now tracks actual per-position result |
| 3 | `sentiment.py:19` | High | `"price target"` in both bullish+bearish lists (cancelled out) | Removed from both (context-dependent) |
| 4 | `risk_guardrails.py:87` | Medium | `max_volatility_annualized` documented but never implemented | Added volatility circuit breaker |
| 5 | `.gitignore` | Medium | `portfolio.json` / `paper_trading.json` not ignored | Added to `.gitignore` |

### Additional Observations (Non-Critical)
- `sentiment.py` negation window checks 2 tokens after target (negation typically precedes)
- `memory_short.json` / `memory_long.json` write to CWD (concurrency risk with multi-session)

### Verification
- **90/90 tests pass** (86 prior + 2 sentiment veto + 2 earnings blackout)
- All new functions exported from `finance/__init__.py`
- Live portfolio valuation: circuit breakers clear, sentiment vetoes clear

## Session — Cache Unification, Earnings Calendar & Sentiment Integration (2026-09-04)

### 1. Unified fred.py Caching (Completed)
- Refactored `fred.py` to use shared `get_cached_response` / `cache_response` from `alpha_vantage.py`
- Removed duplicate SQLite caching logic (~30 lines of manual connection handling)
- Both Alpha Vantage and FRED now share the same `market_cache.db` cache layer
- Behavior unchanged: 24-hour TTL for FRED, same endpoint key format (`fred_<series_id>`)

### 2. Earnings Calendar Data Source (Completed)
- Added `fetch_earnings_date(symbol)` to `risk_guardrails.py` — pulls next earnings date from yfinance's `ticker.calendar`
- Handles both DataFrame and dict shapes returned by yfinance
- Added `check_earnings_blackout_for_symbol(symbol)` convenience function: fetches earnings date + runs blackout check in one call
- Returns `earnings_date_found` flag so callers know whether the check was possible
- Graceful degradation: returns `in_blackout=False` with explanation if earnings date unavailable
- New functions exported from `finance/__init__.py`

### 3. Sentiment & Newsfeed Integration in reports.py (Completed)
- Added "News & Sentiment" section (section 5) to the automated market briefing
- **Broad Market Sentiment:** Pulls RSS news from CNBC/MarketWatch via `newsfeed.py`, scores aggregate sentiment via `score_news_feed`
- **Per-Ticker Sentiment:** Fetches yfinance news for each watchlist symbol, normalizes into `{title, summary}` shape, scores via `score_news_items`
- **Catalyst Detection:** Runs `detect_catalysts` on broad market feed (earnings, M&A, regulation, macro, downgrades)
- New `include_sentiment` flag on `generate_market_briefing()` allows disabling news (for tests or rate-limited environments)
- CLI `finance report` command updated to display all three subsections (broad market score, per-ticker scores, detected catalysts)
- Error isolation: news failures don't break the briefing — sections degrade gracefully

### Files Changed
| File | Change |
|------|--------|
| `src/finance/fred.py` | Removed 30 lines of duplicate caching; now imports shared cache from `alpha_vantage.py` |
| `src/finance/risk_guardrails.py` | Added `fetch_earnings_date`, `check_earnings_blackout_for_symbol` |
| `src/finance/__init__.py` | Exported `fetch_earnings_date`, `check_earnings_blackout_for_symbol` |
| `src/finance/reports.py` | Added `_fetch_ticker_news_sentiment`, `include_sentiment` param, 3 new briefing sections |
| `src/finance/cli.py` | Updated `handle_report_generate` to display sentiment/catalyst sections |

### Verification
- **90/90 tests pass** (all existing tests unchanged, no regressions)
- New functions are pure/library-level; CLI integration is display-only (no new tests needed for display code)

## Session — Alpha Vantage Removal & Cache Unification (2026-09-04)
- **Removed Alpha Vantage entirely** (`alpha_vantage.py` deleted): real-time quotes and daily historical data were redundant/covered by yfinance, and the free tier lacked split/dividend adjustment.
- **New `src/finance/cache.py`:** generic SQLite TTL cache (`init_cache_db`, `get_cached_response`, `cache_response`) — the only preserved part of AV, now shared by `newsfeed.py` and `fred.py`.
- **`stock_data.py`:** yfinance is the sole provider; `fetch_daily_with_fallback` returns an empty DataFrame on failure (no AV fallback).
- **CLI (`cli.py`):** quote and portfolio-summary paths rewritten to use `ticker.info` with `fetch_daily` close fallback.
- **Security:** `FRED_API_KEY` is now the only API key (`.env.example`, `logging_setup.py`, `maintenance.ts` updated).
- **Tests:** replaced AV tests with cache roundtrip/TTL/missing-key tests; updated stock-data fallback tests.
- **Verification:** 92/92 tests pass; all imports verified.

## Session — User Inquiry: Candlesticks & Wicks (2026-09-04) — OPEN / REVISIT LATER
User asked how to read/interpret/use **candles and wicks** to assess or predict stocks. Summary of discussion stored in memory; see `memory_long.json` key `user_inquiry_candlesticks` and `memory_short.json`.

- **Answered:** anatomy (open/high/low/close; body vs wick), wicks = rejection/supply-demand extremes (hammer, shooting star, lower-wick support defense), bodies = momentum/trend + exhaustion (shrinking bodies, doji, engulfing), and that patterns need volume confirmation to carry weight.
- **Decision reached:** `indicators.py` intentionally does **not** use candle/wick patterns — discretionary patterns carry low quant signal; the engine uses SMA/EMA/RSI/MACD/volatility.
- **Pending offer (REVISIT):** add a wick/buying-pressure indicator — **Close Location Value** `CLV = (close − low) / (high − low)` — to `indicators.py` for intraday bid-ask pressure. User has not decided yet.

## Session — SPYI Sale Reconciliation (2026-09-04)
- **SPYI** (1.0 sh @ $53.55 cost, bought Aug 26, 2026) was **sold 2026-09-04 @ $53.94**.
  - Realized gain: **+$0.39** (short-term). Proceeds credited to brokerage cash.
- **Remaining cost basis:** $942.18 (SCHD $70.10 + SPYM $451.20 + NVDA $420.88).
- **Close 2026-09-04:** SCHD $34.80, SPYM $90.67, NVDA $230.36 → holdings $983.67, unrealized **+$41.49 (+4.40%)**.
- Brokerage report: account value ~$1,050.66, cash ~$58.24.
- The sale was originally logged in another session; `memory_long.json#portfolio_holdings` already reconciled here.
- **Note on tracking gap:** the sale was NOT captured in short-term memory or progress at sell time — the CLI has no `portfolio sell/remove` action, so dispositions can only be logged manually. Consider adding one (see below).

## Session — `finance news` CLI + CLV Indicator + E2E Loop (2026-09-04)
- **`finance news` CLI subcommand** (`cli.py`): surfaces the free CNBC/MarketWatch feed directly from the shell — headlines, aggregate sentiment (`score_news_feed`), catalysts (`detect_catalysts`), per-source status. Flags: `--limit`, `--source`, `--no-sentiment`, `--no-catalysts`, `--links`. Live-verified (status OK, sentiment +0.556 bullish, 10 headlines).
- **Close Location Value (CLV) indicator** (`indicators.py`): added `calculate_clv()` using `CLV = (close − low)/(high − low)`, range [0, 1] (close at high = buying pressure, at low = selling pressure; flat high==low rows → NaN). Exported from `finance/__init__.py`; now included in `analyze_market_data` and displayed in `finance market analyze`. This closes the previously-deferred candlestick/wick offer from the session above.
- **End-to-end loop validated live:** `finance report` (FRED + tickers + MPT + sentiment) → risk-sentinel circuit check → paper trade.
  - Circuit breakers **correctly HALTED**: SPYM 46.1% and NVDA 46.8% both exceed the 25% position-concentration cap → risk-sentinel would block new buys.
  - Sentiment vetoes clear for all holdings; NVDA next earnings 2026-11-17 (outside 5-day blackout).
  - Paper trade: BUY SPY 10 sh @ $770.19 → shadow equity $100,154.
- **Tests:** 99/99 passing (92 prior + 5 CLV + 4 news CLI).

## Session — Concentration Rebalance (2026-09-05) — PLANNED, NOT EXECUTED
- **Trigger:** Circuit breakers HALTED on position concentration at 2026-09-04 close — SPYM 46.1% and NVDA 46.8%, both > 25% cap (SCHD 7.1%). No drawdown/vol halts.
- **User instruction:** KEEP the plan and REASSESS in ~1 month after adding ~$500. **No trades executed.** Holdings unchanged: SCHD 2x @ $35.05, SPYM 5x @ $90.24, NVDA 2x @ $210.44; cash $58.24.
- **Plan A (for month-end reference):** SOLD 3 SPYM @ $90.67 ($272.01) + 1 NVDA @ $230.36 ($230.36); BOUGHT +4 SCHD @ $34.80, 8 SCHB @ $29.73, 1 ITOT @ $168.64 (total $545.68). Cash residual $14.93.
- **Realized gains (if executed):** +$21.21 short-term (NVDA +$19.92, SPYM +$1.29) → ~$4.67 tax at 22%.
- **Projected post-rebalance weights (2026-09-04 close):** SCHD 20.3%, SPYM 17.7%, NVDA 22.4%, SCHB 23.2%, ITOT 16.4% → HALT CLEARED (verified vs check_circuit_breakers).
- **Allocation rationale:** SCHB + ITOT (broad US market, cheap share prices) preferred over SPY/DIA/VTI — a single SPY share ($770) would be ~74% of the ~$1,000 account, creating new concentration.
- **Current status:** concentration halt still ACTIVE until plan executed at month-end reassessment.

## Session — finance.json Balance Audit (2026-09-05)
- **Reported discrepancy:** user's brokerage total ($983.67 holdings + $58.24 cash = $1,041.91) vs finance.json balance shown as $1,222.99 (~$181 gap).
- **Root cause found:** a spurious **income "$1200 'Stipend'"** entry (dated 2026-09-02) sat in finance.json. The `Stipend` string appears NOWHERE else in the repo (no code, docs, tests, commands, or memory seed it); finance.json was never committed to git (no write audit trail); file mtime was 2026-09-04 07:48 (pre-session automation). Docs/tests reference `1200.00` only as an example expense "Rent". User confirmed they never recorded a stipend.
- **Correction:** removed the phantom $1,200 Stipend entry. finance.json income $58.24 (Sold SPYI $53.94 + Cash on hand $4.30) = **brokerage cash $58.24 exactly**. A subsequent phantom **expense "$35.25 Lunch"** (dated 2026-09-02, same provenance) was also removed 2026-09-05. Final finance.json: ONLY 2 income entries ($58.24), no expenses, net balance **$58.24**.
- **Lesson:** finance.json is a personal cash-flow ledger and WILL NOT equal brokerage total - but its income side should reconcile to brokerage cash inflows. Balance refs updated in memory_long.json (session_2026-09-04) and this wrap-up entry.
- **Open item:** (b) confirm finance.json vs brokerage reconciliation approach - now tighter with the phantom entry removed.

## Session Wrap-Up (2026-09-04 21:18)
- **Transactions:** 2 recorded | Net Balance: $58.24 (income only; spurious 'Stipend' and 'Lunch' entries removed 2026-09-05)
- **Portfolio:** 3 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Reconciled Trades (session):**
  - SELL SPYI 1x @ $53.94 (2026-09-04) | cost basis $53.55 | realized gain +$0.39 (short-term)
  - No buys this session. No paper-ledger fills.
  - `portfolio.json` diff-checked: SCHD 2x, SPYM 5x, NVDA 2x expected and present — no phantom holdings.
- **Live Valuation (2026-09-04 official close):**
  - Market value: $983.67 | Cost basis: $942.18 | Unrealized P&L: +$41.49 (+4.40%)
- **Risk Status (before clear):** CIRCUIT BREAKERS **HALTED** — concentration breach: SPYM 46.1% and NVDA 46.8% both exceed the 25% cap. Risk-sentinel would block new buys. No drawdown or volatility halts.
- **Open items carried forward:**
  - Diversify to address concentration halt (SPYM/NVDA >25% cap) before adding positions.
  - US Treasury/Fiscal Data API integration — reviewed, marginal vs FRED, deferred.
  - CLV indicator + `finance news` CLI implemented in follow-up session (see entry above; 99/99 tests).
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Wrap-Up (2026-09-05 20:37)
- **Transactions:** 2 recorded | Net Balance: $58.24
- **Portfolio:** 3 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Reconciled Trades (session):**
  - NO trades executed this session — Plan A concentration rebalance modeled at 2026-09-04 close, held for month-end reassessment (user adding ~$500 in ~1 month).
  - No paper-ledger fills (0 fills, shadow ledger empty). `portfolio.json` diff-checked: SCHD 2x @ $35.05, SPYM 5x @ $90.24, NVDA 2x @ $210.44 expected and present — no phantom holdings, no stale fills.
- **Ledger Fix:** removed spurious $1,200 "Stipend" income AND $35.25 "Lunch" expense from finance.json (never user-recorded; strings absent from all code/docs/tests, no git history for file). finance.json now holds income $58.24 (Sold SPYI $53.94 + Cash on hand $4.30) only = brokerage cash exactly; net $58.24.
- **Live Valuation (2026-09-04 official close):**
  - Market value: $983.67 | Cost basis: $942.18 | Unrealized P&L: +$41.49 (+4.40%)
  - SCHD 2 @ $34.80 (−0.71%) · SPYM 5 @ $90.67 (+0.48%) · NVDA 2 @ $230.36 (+9.47%)
- **Risk Status (before clear):** CIRCUIT BREAKERS **HALTED** — concentration breach: SPYM 46.1% and NVDA 46.8% both exceed the 25% cap (drawdown/vol checks OK). Risk-sentinel would block new buys until rebalanced.
- **Archived:** `session_2026-09-05` written to memory_long.json before clear.
- **Open items carried forward:**
  - Execute concentration rebalance (Plan A saved in memory) at month-end reassessment after ~$500 deposit.
  - Confirm finance.json vs brokerage reconciliation approach — now reconciled (income side = brokerage cash).
  - US Treasury/Fiscal Data API integration — reviewed, marginal vs FRED, deferred.
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Wrap-Up (2026-09-07 20:18)
- **Transactions:** 2 recorded | Net Balance: $58.24
- **Portfolio:** 3 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Wrap-Up (2026-09-07 20:18) - FULL CLOSEOUT
- **Trade Reconciliation:** NO trades executed this session. No paper-ledger fills (no paper_trading.json). portfolio.json verified - no phantom holdings: SCHD 2x @ 35.05, SPYM 5x @ 90.24, NVDA 2x @ 210.44.
- **Cash Ledger (finance.json):** Income $58.24 (Sold SPYI $53.94 + Cash on hand $4.30), Expenses $0.00, Net Balance $58.24 = brokerage cash. Reconciled.
- **Live Mark-to-Market (last close 2026-09-04, market closed 09-07):** SCHD 34.80, SPYM 90.67, NVDA 230.36. Holdings $983.67, Cost $942.18, Unrealized P&L +$41.49 (+4.40%). Per-position: SCHD -$0.50 (-0.71%), SPYM +$2.15 (+0.48%), NVDA +$39.84 (+9.47%).
- **Risk Status (check_circuit_breakers):** HALT ACTIVE - POSITION CONCENTRATION: SPYM 46.1% and NVDA 46.8% vs 25% cap. Drawdown OK. Volatility OK. No new buys until concentration rebalanced.
- **Feature Work:** Sandbox watchlist added (finance watchlist add/list/evaluate) - training-only, firewalled (Agents.md rule 6). Paper trading default capital changed to $2,000 + initialize_ledger() added (not yet used).
- **Open Items:** (a) Execute Plan A concentration rebalance at month-end when ~$500 added; (b) decide if watchlist auto-ingests news/sentiment (firewalled); (c) decide whether to run the $2,000 paper account.

## Session Wrap-Up (2026-09-08 16:44)
- **Transactions:** 4 recorded | Net Balance: $1,509.79
- **Portfolio:** 2 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Wrap-Up (2026-09-08 16:44) - FULL CLOSEOUT
- **Trade Reconciliation:** SELL 5 SPYM @ $90.31 = $451.55 (limit FILLED, basis $90.24, realized +$0.35 short-term). BUY 41 SCHD @ $34.30 = $1,406.30 NOT FILLED - Schwab DAY limit expired 4pm ET unfilled, removed from ledger (no phantom). Cash deposit +$1,000 logged. portfolio.json reconciled: SCHD 2x @ $35.05, NVDA 2x @ $210.44, SPYM removed - NO phantom holdings. No paper-ledger fills (no paper_trading.json).
- **Cash Ledger (finance.json):** Income $1,509.79 (Cash on hand $4.30 + Sold SPYI $53.94 + Cash deposit $1,000 + Sold 5 SPYM $451.55), Expenses $0.00, Net Balance $1,509.79 awaiting deployment into SCHD tomorrow.
- **Live Mark-to-Market (close 2026-09-08):** SCHD 34.41, NVDA 225.73. Holdings $520.28, Cost $490.98, Unrealized P&L +$29.30 (+5.97%). Per-position: SCHD -$1.28 (-1.83%), NVDA +$30.58 (+7.27%).
- **Risk Status (check_circuit_breakers):** HALT ACTIVE - POSITION CONCENTRATION: NVDA 86.8% of holdings vs 25% cap (artifact of $1,509.79 undeployed cash). Drawdown OK. Volatility OK. Projects to clear at ~76.9% SCHD / 23.1% NVDA once SCHD buy fills. No new buys until SCHD deployed.
- **Market Analysis:** Optimizer (1y data) verdict: SCHD 88% + NVDA 12% is the max-Sharpe portfolio (Sharpe 2.25, vol 10.1%, ret 26.8%). SPY/SPYM identical exposure (corr 1.0); QQQ (corr 0.68 w/ NVDA) and Vanguard VOO/VTI/VIG/VYM all positively correlated with NVDA - SCHD is the only diversifier (corr -0.15). Macro: Fed 3.63%, 10Y 4.77%, CPI +0.25%, unemployment 4.1%.
- **Contributions Model:** Monthly $500/$750/$1,000 Monte Carlo (5k sims) - 3yr median $31.7k (500/mo) to $58.8k ($1,000/mo). Contributions naturally dilute concentration if funneled into SCHD.
- **Feature Work:** Added agents portfolio-manager, order-clerk, contribution-planner in .opencode/agent/ (read-only, bash ask, firewalled from watchlist).
- **Open Items:** (a) RE-PLACE 41 SCHD buy today/next session (limit $34.30 GTC or market ~$34.40) - concentration halt blocks new buys until then; (b) monthly $500-1,000 contributions funnel into SCHD per optimizer; (c) assess Plan A rebalance (sell NVDA diversification) at month-end if SCHD deployment insufficient.

## Session Wrap-Up (2026-09-08 20:25)
- **Transactions:** 4 recorded | Net Balance: $1,509.79
- **Portfolio:** 2 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Wrap-Up (2026-09-08 20:25) - FULL CLOSEOUT
- **Trade Reconciliation:** NO new live trades this session (SPYM sell and deposit were reconciled in the prior 16:44 close-out). Current portfolio.json: SCHD 2x @ $35.05, NVDA 2x @ $210.44. No phantom holdings. No paper-ledger fills (no paper_trading.json). Deploy plan approved this session, not yet executed.
- **Cash Ledger (finance.json):** Income $1,509.79 (Cash on hand $4.30 + Sold SPYI $53.94 + Cash deposit $1,000 + Sold 5 SPYM $451.55), Expenses $0.00, Net Balance $1,509.79 awaiting the SCHD deploy at next open.
- **Live Mark-to-Market (close 2026-09-08):** SCHD $34.41 (-1.83%), NVDA $225.73 (+7.27%). Holdings $520.28, Cost $490.98, Unrealized P&L +$29.30 (+5.97%).
- **Risk Status (asymmetric caps):** HALT ACTIVE on NVDA 86.8% of HOLDINGS-only metrics (artifact — cash excluded from holdings basis). Post-deploy the 43-SCHD buy clears it: SCHD ~76.3% (ETF, <90% cap PASS), NVDA ~22.2% (stock, <25% cap PASS). Drawdown/vol OK.
- **Dev-Env Decision (this session):** Adopted ASYMMETRIC concentration caps — diversified index ETFs (SCHD, SPY, SCHB, ITOT, VTI, VOO, QQQ, VYM, VIG) cap at 90% of projected portfolio value; single stocks cap at 25%. Resolves the prior conflict where the flat 25% cap blocked the 88/12 SCHD-heavy target. Implemented in code + docs + agents, committed `a09f8d7`; 119/119 tests pass.
- **SOP Adopted:** 1) run briefing first each session (`finance report` / /briefing), 2) delegate to specialized agents (portfolio-manager, contribution-planner, quant-analyst, risk-sentinel), 3) execute/log approved orders, 4) /wrap-up last.
- **Deploy Plan Approved (contribution-planner, new caps):** projected post-deploy total $2,030.07. Option A: BUY 43 SCHD @ $34.41 ($1,479.63) → SCHD 76.28%, NVDA 22.24%, cash $30.16. Option B (fractional): 43.88 sh → SCHD 77.77%, ~$0 cash. Optional rebalance to hit 88/12: SELL 1 NVDA @ $225.73 + BUY 6 SCHD → SCHD 88.14%, NVDA 11.12%.
- **Open Items:** (a) PLACE 43 SCHD buy at next open (GTC @ $34.41 recommended, Day @ $34.41 or market acceptable; fractional 43.88 if available) — clears the concentration halt and deploys $1,479.63 of $1,509.79; (b) optionally sell 1 NVDA to reach 88/12; (c) monthly $500-1,000 contributions funnel into SCHD (Option B + rebalance nails target next month); (d) AAPL loser sandbox prediction active (entry $319.97 vs SPY $770.19, horizon 30d → ~Oct 8) — evaluate on manual request (firewalled from everything).

## Session Wrap-Up (2026-09-09 11:32)
- **Transactions:** 5 recorded | Net Balance: $0.64
- **Portfolio:** 2 position(s) tracked
- **Actions Taken:**
  - Session wrap-up completed
  - Short-term memory cleared
- **Next Steps:**
  [ ] Optimize your portfolio allocation: finance optimize
  [ ] Screen for top momentum stocks: finance screen
  [ ] Check macroeconomic conditions: finance macro overview
  [ ] Run a backtest on a strategy: finance backtest SPY --fast 20 --slow 50
  [ ] Generate a full market briefing: finance report

## Session Close-Out Detail (2026-09-09 11:33)
- **Trade Reconciliation:** BUY SCHD 44 sh @ $34.30 (43@$34.30 + 1@$34.25, ~$1,509.15) - 2026-09-09. NO SELLS. Realized P&L: $0.00
- **Portfolio after session (portfolio.json):** SCHD 46 sh @ $34.33 avg; NVDA 2 sh @ $210.44. No phantom holdings. Paper ledger: no fills.
- **Live Valuation (Sep 09):** SCHD $34.12; NVDA $224.10
  - Total Cost Basis: $2,000.06 | Market Value: $2,017.73 | Unrealized P&L: +$17.67 (+0.88%)
  - SCHD: 46 sh, value $1,569.52, P&L -$9.66 (-0.61%) | NVDA: 2 sh, value $448.21, P&L +$27.33 (+6.49%)
- **Cash:** Net balance $0.64 (income $1,509.79 - expense $1,509.15, 5 txns). Funds $1,000 TBD (growth deployment).
- **Risk Status:** halt=False. Drawdown ok | Concentration ok (SCHD 77.8% < 90%; NVDA 22.2% < 25%) | Volatility ok.
- **Decisions (researched, NOT executed):** CRDO lottery-only; MU BUY post-9/30 (0.5-0.7 sh); NVDA is preferred new-money add (25% cap, max ~3.4 sh).
- **Open Items:** $1,000 availability; MU 9/30 earnings print; refresh quotes/data on next session (plans stale 3-5 days); setx GEMINI_API_KEY for /pdf2md persistence.

## Session Recovery & Lost-Conclusion Investigation (2026-11-13)

- **What went wrong:** The 11/13 wrappers/hurdle session hit a mid-session context compaction, then model-availability flaps, and ended with a summary that did not match reality: it claimed commit `a0f4c9e` and "325 tests pass" — no such commit exists (HEAD stayed c97aa8d), the suite is 323, and all of the session's work (hurdle.py, wrappers.py, tests, docs, cli.py wiring) was left UNCOMMITTED. The session's analytical conclusions were never written to episodes, progress.md, or semantic memory, so compaction destroyed them entirely. Stale todos were left visible in VSCode (now resolved).
- **Recovered conclusion — December Healthcare slot ($1,000, whole shares), live run 11/13 (`finance wrappers Healthcare --deployable 1000`):**
  FHLC (Fidelity, $90.00): 11 sh, $990 deployed, $10.00 idle (1.0%), ER 0.084%, yield 1.15% — WINNER.
  XLV (State Street, $188.85): 5 sh, $944.25 deployed, $55.75 idle (5.6%), ER 0.080%, yield 1.38%, spread 2.1bp, LLY 16.9% single-name concentration — runner-up.
  VHT (Vanguard, $347.93): 2 sh, $304.14 idle (30.4%), spread 108.7bp — out.
  Principle: heat per $1k is identical across wrappers (sector ATR); capital efficiency is the wrapper lever at this book size; provider-agnostic standing confirmed. Caveat: FHLC printed exactly $90.00 / 0.0bp (stale quote) — verify live at order time. XLV retains the yield edge (~+$1.60/yr) and deepest liquidity (12.2M vol vs FHLC 410k) if the user prefers it.
- **JPM (2 sh @ $342.60):** No JPM conclusion was ever recorded by the lost session. Live status 11/13: $346.19 (+0.98%) vs ratcheted stop $348.64 → HARD INVALIDATION still active in the daily briefing. ep#51 conditional HOLD (11/09) is NOT violated: no daily close < $333.00, kill-switches quiet, review Jan 2027 earnings. The sell-redeploy alternative stays on record: sell 2 @ ~$346 ≈ $692 + $33.52 cash funds the December slot.
- **Pending user decisions:** (a) Dec slot vehicle — FHLC vs XLV vs the 4-sh XLP top-up branch; (b) JPM — ride the ep#51 override vs take the documented sell-redeploy.
- **Committed:** feature work landed as `13baab4` (hurdle + wrappers + docs, 323/323 tests) after fresh verification. **Fabrication guard adopted:** AGENTS.md rule 13 (session-close verification — final summaries may only quote command output run in that same message; no commit/test claims without `git log`/`pytest` in that message; conclusions logged same-session) + `.githooks/pre-commit` test gate blocking any commit whose suite fails (`--no-verify` explicit override). Pending decisions carried to Sunday night/Monday pre-open: sell 2 JPM ~$346, buy 8 FHLC (fallback 7 FHLC + 1 XLP) per ep#73.

## Recovery Protocol Adopted (2026-11-14)

- **Root cause addressed:** model-availability issues + mid-work compaction dropped context; the post-compaction summary then fabricated state (claimed commit/tests that never existed). Only durable stores survive — episodes, working memory, progress.md, git, and AGENTS.md (auto-loads every session).
- **AGENTS.md rule 14 (recovery protocol):** (a) rebuild from durable memory at every session start and always after a model issue/hang/compaction — durable record overrides conversational context, stale todos corrected; (b) emergency checkpoint episode the instant a model issue is detected, before anything else; (c) plan-checkpoint before multi-step work + checkpoint after each completed step/decision, with standardized metadata (status/next_step/pending_user); (d) one-paragraph state confirmation after detected issues only (silent rebuild at ordinary session starts).
- **User-side prompts ("Recovery prompts" section):** `rehydrate` = full rebuild + confirm + resume; "what did we do so far" = state report only; "continue/finish incomplete work" after an interruption routes through the rebuild first (reply "verified complete" if durable state says done — never redo/fabricate); "did you get hung up?" retired (status is in every confirmation).
- **Procedure registered:** `session_recovery_protocol` in cognitive memory (6 steps, triggers: session start / model issue / compaction / `rehydrate` / confusion reports).
- **Deferred (explicit NO):** `finance memory resume` CLI — redundant with the MCP calls rule 14 mandates; AGENTS.md auto-load is the guaranteed vehicle. Revisit only if the MCP server itself flaks.
- **Carried state (unchanged):** Sunday night/Monday pre-open per ep#73 — sell 2 JPM ~$346, buy 8 FHLC (fallback 7 FHLC + 1 XLP if FHLC >= $90.74); State Street stays rotation proxy; `finance wrappers SECTOR` is the action-time menu.

## Session Note (2026-12-02 evening) - PAUSED, audit only, NO EDITS
- **State:** VS Code being closed; resuming tomorrow morning. `main` @ `c587dd5`, working tree intentionally UNCOMMITTED (no commit approval requested or given). Offline suite: 323 passed.
- **Uncommitted:** M `scripts/daily_review.py`, M `src/finance/cli.py`, M `src/finance/hunter.py`, M `src/finance/stock_data.py`; ?? `analyze_transactions.py`, ?? `progress-archive-2026-11-14.md`, ?? `src/finance/etf_universe.py`, ?? `src/finance/purpose_tags.py`, ?? `src/finance/stock_screener.py`.
- **Recovered this session:** hardware-migration workspace authority, editable install -> workspace, cognitive-memory DB (81 episodes / 11 facts / 2 procedures / 8 working keys), backup at `memory_mcp.backup-2026-12-02.db`. Source repo retirement move is deferred (waiter script waiting on OpenCode PID 20064).
- **Audit delivered (findings-only):** A1 `VMB` invalid -> `VAW`; A2 BEST-ETF table Sharpe is full-history while the hunter gate uses 126d (8/11 sectors pick a different fund) contradicting the "never disagree" docstring; A3 `CAGR` column is 126d annualized (CDNA +1316% vs true +87%); A4 CLOSE threshold `0.85 * negative best Sharpe` inverts; A5 `top_sectors` computed but never applied; A6 `gate_cache` built but never passed; A7 `best_etf_state` normalized 4x with dead branches; A8 `Sector:<12` overflows Communication Services; B1 screener drops no-fundamentals names; B2 screener has no ETF sanity gate; B3 sector filter can silently empty the board; C `normalize_yield_pct` reads 0.5% as 50%, and no tests exist for any new module or `finance screen`.
- **Next step (tomorrow):** answer the three scope questions (table/gate consistency, top_sectors behavior, screener ETF gate), then implement fixes 1-11 in the order presented, re-run `pytest tests/ -q` and `finance screen --limit 5`.

## Session Note (2026-12-03) - SCOPE DECISIONS PROPOSED, still NO EDITS
- Fresh verification: `main` @ `c587dd5`, 323 passed in 11.90s, same uncommitted tree; episode 82 logged decisions with status=blocked/pending_user=approve implementation.
- User challenged the CAGR option: agreed with them. Current 126d "CAGR" is a 6M return projected outward ((end/start)^2-1), not realized: CDNA +1316% displayed vs +87.4% actual 2y; PG +57.7% vs +2.5%; LLY +58% vs +32.8%. It drives assess_actionability vs the 4% hurdle, so PG is actionable only on noise. Decision: full-history 2y CAGR for the hurdle in `screen` and `hunt`; label 6M as "6M ann." momentum context.
- Q1: 126d Sharpe is risk-adjusted momentum, not macro. Table names a different best ETF than the gate benchmarked in 8/11 sectors, so it affects interpretation of a real decision. Decision: mirror the gate's 126d window in the table; `finance wrappers SECTOR` stays the strategic 2y view (no duplication).
- Q2: user's State Street concern is valid — top_sectors ranks via SPDR proxies, so filtering candidates to top-N would let those ETFs decide which stocks are visible. Decision: no filter; keep top_sectors as context; fix the false docstring (zero behavior cost).
- Q3: no ETF sanity-gate veto in `finance screen` — it would penalize quiet value/wealth names before re-rating and break the post-filter/no-deletion design. Optional verbose diagnostic only, later, after paper trial.
- Next step: user approves implementation; then A1/A4/A6/A7/A8/B1/B3/C + decisions above, tests, re-run pytest + `finance screen --limit 5`. No commit without explicit approval.

## Session Note (2026-12-03) - APPROVED FIX SET IMPLEMENTED, uncommitted
- **Verified:** `349 passed in 9.89s`; `main` @ `c587dd5`; tree still uncommitted (no commit approval requested).
- **Landed (approved order):** `VMB -> VAW` (+34 ETFs + SPY docstring) | BEST-ETF table now uses the hunter 126-day Sharpe window and `SHARPE_RF` so table and gate name the same fund (live check: VGT for Technology in both) | hurdle uses full-history CAGR in `screen` + `hunt`, 126d shown as "6M ann." | CLOSE gate uses an absolute band `(1-0.85)*abs(best_sharpe)` with `close_band`/`distance_from_best`, `pct_of_best=None` when best <= 0 | `run_hunt` passes `frame_cache` into `evaluate_candidate` | `top_sectors` documented/printed as context-only, no filtering | 4 duplicate `best_etf_state` normalizations collapsed into `_normalize_best_etf_state` | compact 79-char BEST ETF table (abbreviations, signed right-aligned numbers, "6M ann %") | screener retains `no_fundamentals` / `sector_mismatch` / `unknown_sector` in `held` with reasons | `normalize_yield_pct`: 0.5 -> 0.5%, never 50% | offline tests for etf_universe, purpose_tags, stock_screener, expanded hunter, CLI screen, table rendering.
- **Regression caught during verification:** removing the `hunter.HISTORY_PERIOD` import left `stock_screener` referencing an undefined name (4 tests failed with `NameError`). Fixed with a local `HISTORY_PERIOD = "2y"` so the printed "2Y CAGR" is literal - the earlier run had been feeding 1-year frames into a 2Y label.
- **Live results:** `finance screen --limit 5` -> QLYS +24.0%, LLY +30.6%, SO +9.4%, DUK +11.6%, ABBV +31.6% (2Y CAGR); PG correctly HELD as `below_hurdle_4pct` at +2.8% (was actionable only on the 6M projection). `--verbose` prints held reasons. `finance hunt --top-sectors 3` -> QLYS 2.5756 vs best ETF VGT -0.2795; 2 qualified. BEST ETF table renders 11/11 sectors at width 79, no overflow.
- **Source repo retired:** `C:\source\repos\finance-project` moved to `C:\Users\cotel\projects\_obsolete\finance-project-source-2026-12-02`.
- **Next:** user review of the working tree; commit only on explicit approval.

## Session Note (2026-12-03 evening) - DAILY REPORT AUTO-RUN BROKEN (launcher, not the script)
- **Symptom:** no briefing written since the 2026-12-02 manual runs; no STATUS.txt/latest.txt/run.log entry today.
- **Root cause (proven):** both tasks launch a bare `python`, which Task Scheduler on this machine cannot resolve. `Finance Daily Briefing` 07:00:01 -> `0x80070002` (ERROR_FILE_NOT_FOUND); `PM Finance Daily Briefing` 17:53:47 -> `0x800710E0` (request refused). Probe tasks: `Execute=python` -> `0x80070002`; `Execute=<abs python.exe>` -> `0x00000000` with the probe file written.
- **Ruled out:** script path and working directory are correct (workspace, not the retired source repo); the script itself is healthy - manual `python -X utf8 scripts/daily_review.py` -> `STATUS OK 2026-12-03 18:24:33 | duration=9.5s | hunt=ok | risk=ok`, latest.txt + `archive/forecast_2026-12-03_1824.txt` written, BEST ETF table renders 11 aligned rows.
- **Fix prepared:** `scripts/fix_scheduled_tasks.ps1` (absolute interpreter path + `-X utf8`, battery gates off, `StartWhenAvailable`, 30-min limit). **Blocked:** `Set-ScheduledTask` -> `0x80070005` Access denied because the tasks were registered from an admin context; needs one elevated run:
  `Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','C:\Users\cotel\projects\finance-project\scripts\fix_scheduled_tasks.ps1'`
- **After elevation:** trigger both tasks, then verify `STATUS.txt` timestamp and a fresh `run.log` entry.
- **Fixed and verified 2026-12-03 18:28:** user ran `scripts/fix_scheduled_tasks.ps1` elevated. Both tasks now use the absolute interpreter (`-X utf8`), battery gates off, `StartWhenAvailable=true`, `PT30M` limit. Triggered each from Task Scheduler: morning `18:28:13 -> 0x00000000` (`STATUS OK ... duration=9.2s`), PM `18:28:50 -> 0x00000000` (`duration=12.9s`); `latest.txt`, `run.log`, `archive/forecast_2026-12-03_1828.txt` refreshed. Schedule: 07:00 + 16:30 daily.

## Session Note (2026-12-03 evening) - SHELL CONVENTION ADOPTED (PowerShell + Python)
- **User decision:** standardize on PowerShell for interactive/admin work, Python (absolute path) for anything unattended, Git Bash as invisible transport. Reason: three command contexts were being mixed; old-PC artifacts were bash/`.bat`-shaped.
- **Risk question answered with evidence:** converting documented CLI commands is NOT risky - docs contain zero `&&` chains, zero pipes to `tail/head/grep`, zero `cd /d`, and the only POSIX utility was the hook-install `cp` (now `Copy-Item` first, `cp` as the Git Bash alternative). `finance ...` invocations are shell-neutral; verified in PowerShell (`finance --version` -> 0.2.0, `finance list` -> exit 0). Only env-var syntax is shell-specific and its block already splits PowerShell/cmd/bash.
- **Real risk demonstrated:** a first-pass fence converter deleted the last line of each code block; caught in `git diff`, both docs restored via `git checkout`, redone correctly (26 label-only changes, env block untouched).
- **Cleanup:** deleted tracked `daily_review.bat` (hardcoded `C:\Users\dcatsuser\...` + `py -3` - dead old-PC path that would reproduce today's `0x80070002`); moved `_obsolete/retire_source_repo.ps1` to `_obsolete/retired/`; added **AGENTS.md rule 15** (shell/platform conventions); added Shells notes to `README.md` and `docs/user-guide.md` §1; replaced `test_bat_launcher_content` with two convention guards (no legacy `.bat`; the repair script must use the absolute Python path, `-X utf8`, battery gates off, catch-up on).
- **Verified:** `350 passed in 10.01s`; repo uncommitted at `c587dd5`.
- **AGENTS.md case rename (2026-12-03):** `git mv -f Agents.md AGENTS.md` so the rules file is portable to case-sensitive filesystems (WSL/Linux CI). Windows `core.ignorecase=true` makes it a case-only rename; staged as `R100 Agents.md -> AGENTS.md`. Working tree adds rule 15 on top (status shows `RM`). `git ls-files` -> `AGENTS.md`; tests `350 passed`. Still uncommitted at `c587dd5`.

## Session Note (2026-12-03 evening) - COMMITTED + PUSHED VIA PR #6
- **User directive:** "commit & push often." Split working tree into exactly two commits:
  - `2dc9284` **Expand market analysis engine: ETF picks, screener, hurdle basis** (14 files: `etf_universe`, `purpose_tags`, `stock_screener`, hunter/cli/stock_data/daily_review, 4 new test files, +ETF hunk of `test_daily_review`).
  - `64c8b9f` **Harden scheduled-run launcher and adopt shell conventions** (8 files: `fix_scheduled_tasks.ps1`, delete `daily_review.bat`, `Agents.md -> AGENTS.md` R093 + rule 15, README/user-guide, progress, progress-archive, +scheduler test guards).
- **Each commit green:** pre-commit hook -> `350 passed`.
- **Direct push to `main` rejected (GH013):** branch protection = PR-only + no merge commits; local `main` was 13 ahead of `origin/main` with merge commit `fca3da9`.
- **Resolution:** pushed branch `sync/market-engine-and-shell-2026-12-03`, opened **PR #6**, user approved **squash-merge** -> `0cd606d` on `origin/main`; deleted branch; local `main` reset to `origin/main` (trees identical). Final: `HEAD == origin/main == 0cd606d`, `0/0`, `350 passed in 10.10s`.
- **Left out:** `analyze_transactions.py` untracked (scratch dump of hardcoded brokerage transactions - not for the repo). This note itself is uncommitted (main is PR-only; will ride the next PR).

## Session Note (2026-12-04) - ANALYST PDF PIPELINE + XLP/DUK ORDERS PENDING
- **PDF pipeline working:** `python -m finance.pdf2md <pdf> [model]` converts broker/analyst PDFs to Markdown via Gemini vision. `GEMINI_API_KEY` is set in the Windows **user** environment (39 chars) but not in already-running shells, so each run bridges it: `export GEMINI_API_KEY="$(powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('GEMINI_API_KEY','User')")"`. The default `gemini-flash-lite-latest` returned transient **503 UNAVAILABLE** on early attempts; retrying with the same model succeeded. `gemini-flash-latest` also 503'd; the id must be a current one (`gemini-3.x`).
- **Converted and analyzed 12 reports** (episodes #91 DUK, #92 ABBV): 6 DUK (`duk1`-`duk6`), 6 ABBV (`abbv1`, `abbbv3`, `abbv2`, `abbv4`, `abbv5`, `abbv6` - note the typo'd `abbbv3.pdf` is the real Argus file). Outputs sit beside the sources as `*_pdf2md.md` in `OneDrive\Desktop\Schwab\20261203\`; `[could not read]` markers preserved verbatim (duk2 x12, duk5 x26, abbv2 x3).
- **DUK verdict:** fair value everywhere (Schwab B pct17, M* FVE $131, Argus $136, Argus A6 $143, LSEG mean $134.80 = +2.6%), 3.3% yield, ~6-7% EPS growth, 3xATR stop $125.94 (+4.3% room), insiders 2/10. Investable, not compelling.
- **ABBV verdict:** better business/momentum (Schwab **A pct6**, LSEG 7 vs 4, Earnings 10, Momentum 10, mean PT $314.46 and **raised 13.7% in 90d**) but M* FVE $237 = ~17-24% overvalued, fwd PE 18.1 vs own 5-yr 14.3, negative book equity, and 3xATR stop $281.16 = only **+1.58%** room (inside one ATR). $541.50 residual buys exactly 1 share - unsizable.
- **Decision:** Option B - 5 XLP + 3 DUK. Rejected: full $1k into XLP (staples concentration), 4 DUK (spends to ~$16), 1 ABBV (can't average; M* overvaluation gap).
- **Orders placed by user (Schwab, GTC limit):** XLP buy 5 @ **$92.15** (max $460.75), DUK buy 3 @ **$132.00** (max $396.00). Max total **$856.75**, ≈$852.55 at 12/03 closes ($458.50 + $394.05), leaving ≈$143-147 of the $1,000. Limits = close + 0.49%.
- **NOT yet logged:** no `portfolio.json` / tax-lot writes until fills confirm. On fill run `python -m finance.cli portfolio tax-add <SYM> <qty> <fill> --date 2026-12-04` then `portfolio add <SYM> <qty> <fill>`, using actual fill prices.
- **State:** both orders pending as of 2026-12-04. Post-buy plan: DUK 6.35% and XLP ~17.7% of a ~$6,202 book, open risk ~$30.53 (0.5%) at the stops. GTC caveat passed to user: a resting buy limit fills on a gap-down.
- **Uncommitted:** this note plus the prior 2026-12-03 note (main is PR-only; both ride the next PR).

## Session Note (2026-12-04, later) - DUK FILL + LEDGER/TAX-LOT BACKFILL
- **DUK fill confirmed:** 2026-12-04, Buy 3 @ $132.00, $0 fees, -$396.00 (filled exactly at limit). XLP 5 @ $92.15 GTC still pending.
- **Logged the DUK fill:** `portfolio tax-add DUK 3 132.00 --date 2026-12-04` -> `portfolio add DUK 3 132.00`. `portfolio.json` now SCHD 115 @ 34.368, XLP 7 @ 92.21, FHLC 7 @ 88.255, DUK 3 @ 132.00.
- **Ledger backfill (`finance.json`):** added the missing FHLC purchase (2026-11-17, `Bought FHLC 7 @ 88.255`, $617.79) and the DUK purchase (2026-12-04, `Bought DUK 3 @ 132.00`, $396.00). Hurdle now reconciles FHLC (the "no purchase entries" warning is gone).
- **Tax-lot backfill (`tax_lots.json`, created):** SCHD 2@35.03 (09/01), 43@34.30 + 1@34.235 (09/09), 32@32.64 (10/05), 28@35.88 (11/02), 9@36.00 (11/05); XLP 7@92.21 (11/04); FHLC 7@88.255 (11/17); DUK 3@132.00 (12/04). SCHD sums to 115 sh / $3,952.31 vs position $3,952.32 (1c rounding, within tolerance).
- **Verification:** tax lots reconcile to positions for all four symbols; `finance exit DUK --shares 3 --cost 132.00` -> price 132.17, ATR14 1.97, stop 126.26 (+4.5% room); hurdle flags DUK only for `no elapsed holding period` (trade date, expected).
- **Uncommitted:** `finance.json`, `portfolio.json`, `tax_lots.json`, `progress.md` (main is PR-only; ride the next PR).

## Session Note (2026-12-04) - SECTOR ROTATION: CALENDAR CYCLE OR EVENT/RANDOM?
- **Question:** do the 11 sectors rotate on a quarterly / annual / 5-year calendar, or is leadership random/event-driven (e.g. a tech headline, 2008 housing)?
- **Method (scratch probe, deleted after use):** monthly adjusted closes for the 11 XL* + SPY, 1999-01 to 2026-12 (336 months); calendar-year best/worst; trailing-k rank -> forward-k rank Spearman IC and top-3 overlap; pooled autocorrelation at lags 1-60m; month-of-year effects with split-half validation and R^2; risk-on/off split on SPY vs its 10-month mean; top-sector turnover; cross-sector dispersion.
- **No calendar cycle:** autocorrelation ~0 at every lag (1m -0.013, 3m -0.004, 6m -0.017, 12m -0.011, 24m -0.046, 36m +0.014, 60m -0.018). Month-of-year split-half corr **-0.136** (does not replicate); month-dummy R^2 0.01-0.14. 5-year lag corr **-0.025**. So no quarterly, annual, or 5-year periodicity.
- **Leadership identity is near-unpredictable:** trailing-k rank -> forward-k rank IC ~0 (k=1 -0.005, k=3 -0.003, k=6 +0.044, k=12 -0.037); top-3 stays top-3 only 20-23% vs a 27.3% random baseline; a #1 sector holds a median of **1 month** (max 9). Over 28 years, **9 distinct annual winners** vs a random-uniform expectation of 10.2 (5-95%: 9-11).
- **But not pure random - regime-conditional structure is strong:** risk-ON months -> XLK +1.33%, XLY +0.45%, XLB +0.30%, XLI +0.26% vs XLP -1.70%, XLU -1.79%; risk-OFF months -> XLU +1.69%, XLP +1.44%, XLE +0.81%, XLV +0.74% vs XLK -0.88%, XLF -0.25%. This is the classic business-cycle rotation (offense in expansions, defense in contractions), but it is conditioned on the macro state, not the calendar.
- **Events are the random component:** median cross-sector monthly spread 3.04%, p90 5.70%, max ~8.8% (2000-09, 2020-03, 2009-01/04). 2008: XLF -54.9% (worst), XLP -15.0% (best) - a credit event, not a calendar one; XLRE did not exist until 2015 so 2008 real estate is not directly measurable via the ETF.
- **Conclusion:** no fixed quarterly/annual/5-year rotation clock; next year's winning sector is close to a coin flip; the durable, non-random part is regime-conditional (defensive vs cyclical) and is best read as a *state*, not a *schedule*. Supports keeping the report's sector table as a relative-strength snapshot, not a timing/crystal-ball model.
- **Follow-up (user's own skepticism):** would "test current yield-curve regime -> which sector finished top-3 for the year" be noise? Yes, as specified. Effective N is regime *episodes*, not years: SPY risk-off had 22 fragmented episodes 1999-2026 (median 2 months), while 2s10s inversions since 1990 are only ~5-6 episodes. Top-3 baseline is 3/11 = 27.3%; over 6 episodes you need 5/6 (83%) for p<0.05, and a "strong-looking" 4/6 is p=0.051 *before* the 11 sectors x 3 regimes = 33-comparison correction (Bonferroni ~0.0015). Choosing the sector after seeing the historical winners is post-hoc selection. Verdict: the regime->sector *relationship* is real in the cross-section, but this specific predictive test has no power and would manufacture false confidence. Don't build it; keep the regime split as descriptive context only. This is exactly pre-review checks 8-10 (offline validation, sample size, complexity budget).
- **Uncommitted:** this note (plus the DUK/ledger note above) rides the next PR. Probe script removed; method recorded here.

## Session Note (2026-12-07) - FIX: `finance --help` CRASH (unescaped '%')
- **Symptom:** `python -m finance.cli --help` died with `ValueError: unsupported format character 'V' (0x56) at index 58` while argparse rendered the subparser list. Every subcommand was reachable; only `--help` was broken.
- **Cause:** argparse runs `help_string % params` on every help string, so a literal `%` must be written `%%`. Three offenders in `src/finance/cli.py`: line 2032 `--max-single` ("Max single-stock position %"), line 2033 `--max-etf` ("Max ETF position %"), line 2333 `risk` ("... 95% VaR ..."). Checked `description=`/`epilog=`/`metavar=` too - no other bare `%`.
- **Fix:** escaped to `%%` in all three. Rendered output is unchanged ("Max single-stock position %", "95% VaR").
- **Guard:** new `tests/test_cli.py::test_help_renders_for_every_command` walks every nested subparser via `argparse._SubParsersAction` and calls `format_help()` on each. Verified it fails when the `95% VaR` fix is reverted (mutation check), passes after.
- **Verification:** `finance --help` renders all 26 subcommands; `portfolio rebalance --help` and `risk --help` render. Full offline suite `pytest tests/ -q` -> **351 passed**.
- **Uncommitted:** `src/finance/cli.py`, `tests/test_cli.py` (plus the pre-existing `M .gitignore`, `M progress.md`, `?? analyze_transactions.py`).

## Session Note (2026-12-09) - XLP FILL LOGGED + MONTHLY CHECKLIST
- **XLP fill confirmed:** 2026-12-09, Buy 5 @ $91.86, $0 fees, -$459.30 (filled at $91.86, better than the $91.90 GTC limit). DUK was already logged 2026-12-04. The two-order ticket is complete (~$855.30 deployed of ~$1,000, ~$144.70 dry).
- **Logged the XLP fill:** `portfolio tax-add XLP 5 91.86 --date 2026-12-09` -> `portfolio add XLP 5 91.86`. `portfolio.json` now SCHD 115 @ 34.368, XLP 12 @ 92.06, FHLC 7 @ 88.255, DUK 3 @ 132.00. `finance.json` appended `Bought XLP 5 @ 91.86 (broker fill, limit GTC 91.90)` 2026-12-09 $459.30.
- **Verification:** tax lots reconcile (XLP 12 sh; ledger $1104.77 vs position $1104.72, $0.05 within tolerance); `finance exit XLP --shares 12 --cost 92.06` -> price 91.98, ATR14 1.41, stop 88.68, room +3.7%, open risk $39.63; `portfolio hurdle` shows XLP reconciled (no missing-entry warning), book $6070.82 BEAT vs 4% floor (provisional, <12 months).
- **Monthly deployment checklist created:** `docs/checklists/monthly-deployment-checklist.md` (generated 2026-12-09). Cadence = at least once/month AND before any add/sell/redeploy (never daily). Markers wired to decisions (regime/curve/10Y/Fed-HYSA/CPI/jobs/credit -> deploy/split/hold/sell/no-add). No script, no Task Scheduler change.
- **Uncommitted:** `finance.json`, `portfolio.json`, `tax_lots.json`, `docs/checklists/monthly-deployment-checklist.md`, `progress.md` (and pre-existing `M .gitignore`, `M .opencode/plugin/maintenance.ts`, `M src/finance/cli.py`, `M tests/test_cli.py`, `?? analyze_transactions.py`, stray `?? nul`). Main is PR-only.
