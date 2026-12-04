# Finance CLI

A simple personal finance tracking command-line utility with a market-intelligence suite.

> **Shells:** the commands below are shell-agnostic - they invoke the `finance`
> executable (or `python -m finance.cli`) and work identically in PowerShell
> (the Windows default), cmd, and Git Bash. Only environment-variable syntax
> differs; see `docs/user-guide.md` §2.

## Install

```
pip install -e .[dev]
```

## Usage

```
# Add an income transaction
finance add income 1500.00 "Salary" --date 2026-09-01

# Add an expense transaction
finance add expense 45.50 "Groceries" --date 2026-09-02

# List all transactions
finance list

# Show financial summary
finance summary
```

### Market intelligence

```
finance quote SPY                 # market quotes
finance price SPY                 # price history & indicators

finance alert add SCHD above 40   # price alerts (list/check/rm)
finance insider JPM               # insider + congressional trades
finance scan                      # chart setups across portfolio + SPY
finance entry SCHD                # WHEN/HOW entry card for a setup
finance odds SPY                  # time-machine base rates for the current state
finance earnings JPM              # surprise history, revisions, blackout
finance exit JPM                  # staged exit plan (trailing stop, scale-outs)
finance risk                      # portfolio heat, VaR, concentration
finance budget --cash 1000        # monthly burn / savings rate / runway
finance trials                    # paper feature-trial scoreboard
finance wrappers Healthcare       # sector ETF wrapper comparison (read-only)
```

Paper trading: dark horses stage to the paper ledger (`finance hunt --stage-paper`);
feature trials open automatically only for qualified candidates that also show a
scanner setup (tagged `feature_trial`, never influencing real sizing).

### Daily briefing

`scripts/daily_review.py` (Task Scheduler) writes `daily_reports/latest.txt`:
macro regime, sector rotation, prune list, dark-horse hunt, portfolio health
(ATR stops + exit plans), chart setups with odds, risk dashboard (heat/VaR),
earnings heads-up, alerts, and feature trials. Each section renders only when
it has content and fails in isolation; `--no-hunt/--no-scan/--no-risk/--no-trials`
disable optional sections.

## Development

Run tests with pytest (fully offline):

```
python -m pytest
```

Commits are gated by `.githooks/pre-commit`, which runs the full offline
suite and blocks the commit if anything fails. Install it once per clone
(Git runs the hook through its bundled `sh`, so the file itself stays a
POSIX script):

```
# PowerShell
Copy-Item .githooks/pre-commit .git/hooks/pre-commit

# Git Bash
cp .githooks/pre-commit .git/hooks/pre-commit
```
