"""Budget manager: monthly income/expense ledger, burn, savings rate, runway.

A deliberately simple personal-finance module. All figures are monthly USD.
Storage follows project conventions: atomic JSON writes, advisory file lock,
audit trail, loud failure on malformed data (never silently reset user data).

The budget is advisory bookkeeping only: it never touches positions, never
executes anything, and is completely separate from portfolio valuation.
"""

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from finance.jsonstore import (
    PROJECT_ROOT,
    FileLock,
    atomic_write_json,
    resolve_path,
)

DEFAULT_BUDGET = PROJECT_ROOT / "budget.json"
KINDS = ("income", "expense")
MAX_NAME_LEN = 40


def _now():
    return datetime.now(timezone.utc).isoformat()


def _coerce_amount(amount) -> float:
    try:
        value = float(str(amount).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"Amount must be a number, got {amount!r}.") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Amount must be a finite number greater than zero.")
    return round(value, 2)


def _coerce_name(name) -> str:
    text = str(name or "").strip()
    if not text or len(text) > MAX_NAME_LEN:
        raise ValueError(f"Name must be 1-{MAX_NAME_LEN} characters, got {name!r}.")
    return text


def empty_budget() -> dict:
    return {"incomes": [], "expenses": []}


def load_budget(db_path: Path | None = None) -> dict:
    """Load and schema-validate the budget store (fails loudly on corruption)."""
    db_path = resolve_path(db_path, DEFAULT_BUDGET)
    if not db_path.exists():
        return empty_budget()
    try:
        with open(db_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Budget store '{db_path}' is corrupted (invalid JSON): {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"Budget store '{db_path}' must contain a JSON object.")
    for key in ("incomes", "expenses"):
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise ValueError(f"Budget '{key}' must be a list.")
        for e in entries:
            if not isinstance(e, dict) or "name" not in e or "amount" not in e:
                raise ValueError(f"Budget '{key}' contains a malformed entry: {e!r}")
    return {"incomes": data.get("incomes", []), "expenses": data.get("expenses", [])}


def save_budget(data: dict, db_path: Path | None = None, *, audit: bool = True) -> None:
    db_path = resolve_path(db_path, DEFAULT_BUDGET)
    atomic_write_json(
        db_path,
        data,
        audit=audit,
        audit_action="budget_write",
        audit_detail=f"{len(data.get('incomes', []))} income(s), {len(data.get('expenses', []))} expense(s)",
    )


def _upsert(entries: list[dict], name: str, amount: float) -> dict:
    entry = {"name": name, "amount": amount}
    for i, e in enumerate(entries):
        if e["name"].lower() == name.lower():
            entries[i] = entry
            return entry
    entries.append(entry)
    return entry


def add_line(kind: str, name: str, amount, db_path: Path | None = None) -> dict:
    """Add (or upsert by name) an income or expense line. Kind: income|expense."""
    if kind not in KINDS:
        raise ValueError(f"Kind must be one of {KINDS}, got {kind!r}.")
    name = _coerce_name(name)
    amount = _coerce_amount(amount)
    key = f"{kind}s"
    with FileLock(resolve_path(db_path, DEFAULT_BUDGET)):
        data = load_budget(db_path)
        entry = _upsert(data[key], name, amount)
        save_budget(data, db_path)
    return entry


def remove_line(kind: str, name: str, db_path: Path | None = None) -> dict | None:
    """Remove a line by (case-insensitive) name. Returns the removed entry or None."""
    if kind not in KINDS:
        raise ValueError(f"Kind must be one of {KINDS}, got {kind!r}.")
    key = f"{kind}s"
    with FileLock(resolve_path(db_path, DEFAULT_BUDGET)):
        data = load_budget(db_path)
        entries = data[key]
        target = str(name or "").strip().lower()
        for i, e in enumerate(entries):
            if e["name"].lower() == target:
                removed = entries.pop(i)
                save_budget(data, db_path)
                return removed
    return None


def budget_summary(data: dict, cash: float | None = None) -> dict:
    """Pure summary math: burn, savings rate, runway, warnings."""
    income_total = round(sum(float(e["amount"]) for e in data.get("incomes", [])), 2)
    expense_total = round(sum(float(e["amount"]) for e in data.get("expenses", [])), 2)
    net = round(income_total - expense_total, 2)
    savings_rate = (net / income_total) if income_total > 0 else None

    runway_months = None
    if cash is not None and net < 0:
        runway_months = round(float(cash) / abs(net), 1)

    warnings = []
    if income_total == 0:
        warnings.append("No income recorded - savings rate undefined.")
    if net < 0:
        warnings.append(f"Spending exceeds income by ${abs(net):,.2f}/mo.")
    elif savings_rate is not None and savings_rate < 0.10:
        warnings.append(f"Savings rate {savings_rate*100:.1f}% is below 10%.")
    if income_total > 0 and expense_total > 0:
        top = max(data.get("expenses", []), key=lambda e: float(e["amount"]))
        share = float(top["amount"]) / income_total
        if share > 0.40:
            warnings.append(f"Single expense '{top['name']}' is {share*100:.0f}% of income.")

    return {
        "income_total": income_total,
        "expense_total": expense_total,
        "net_monthly": net,
        "savings_rate": savings_rate,
        "runway_months": runway_months,
        "top_expense": max(data.get("expenses", []), key=lambda e: float(e["amount"])) if data.get("expenses") else None,
        "warnings": warnings,
    }
