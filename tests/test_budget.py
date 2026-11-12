"""Offline tests for the budget manager (finance.budget)."""

import pytest

from finance.budget import (
    add_line,
    budget_summary,
    empty_budget,
    load_budget,
    remove_line,
    save_budget,
)


def test_add_and_load_roundtrip(tmp_path):
    db = tmp_path / "budget.json"
    add_line("income", "Salary", 4200.0, db)
    add_line("expense", "Rent", 1500, db)
    data = load_budget(db)
    assert data["incomes"] == [{"name": "Salary", "amount": 4200.0}]
    assert data["expenses"] == [{"name": "Rent", "amount": 1500.0}]


def test_add_upserts_by_name(tmp_path):
    db = tmp_path / "budget.json"
    add_line("expense", "Rent", 1500, db)
    add_line("expense", "rent", 1600, db)
    data = load_budget(db)
    assert len(data["expenses"]) == 1
    assert data["expenses"][0]["amount"] == 1600.0


def test_add_validates(tmp_path):
    db = tmp_path / "budget.json"
    with pytest.raises(ValueError):
        add_line("salary", "X", 100, db)
    with pytest.raises(ValueError):
        add_line("income", "X", 0, db)
    with pytest.raises(ValueError):
        add_line("income", "X", -5, db)
    with pytest.raises(ValueError):
        add_line("income", "X", "abc", db)
    with pytest.raises(ValueError):
        add_line("income", "", 100, db)


def test_remove_line(tmp_path):
    db = tmp_path / "budget.json"
    add_line("expense", "Rent", 1500, db)
    removed = remove_line("expense", "RENT", db)
    assert removed == {"name": "Rent", "amount": 1500.0}
    assert load_budget(db)["expenses"] == []
    assert remove_line("expense", "Rent", db) is None


def test_summary_math():
    data = empty_budget()
    data["incomes"] = [{"name": "Salary", "amount": 5000.0}]
    data["expenses"] = [{"name": "Rent", "amount": 1500.0}, {"name": "Food", "amount": 500.0}]
    s = budget_summary(data, cash=12000.0)
    assert s["income_total"] == 5000.0
    assert s["expense_total"] == 2000.0
    assert s["net_monthly"] == 3000.0
    assert s["savings_rate"] == pytest.approx(0.60)
    assert s["runway_months"] is None  # accumulating, not burning
    assert s["top_expense"]["name"] == "Rent"
    assert s["warnings"] == []


def test_summary_burn_and_runway():
    data = empty_budget()
    data["incomes"] = [{"name": "Salary", "amount": 2000.0}]
    data["expenses"] = [{"name": "Rent", "amount": 3000.0}]
    s = budget_summary(data, cash=9000.0)
    assert s["net_monthly"] == -1000.0
    assert s["savings_rate"] == pytest.approx(-0.50)
    assert s["runway_months"] == pytest.approx(9.0)
    assert any("exceeds income" in w for w in s["warnings"])


def test_summary_no_income_warning():
    data = empty_budget()
    data["expenses"] = [{"name": "Rent", "amount": 1000.0}]
    s = budget_summary(data)
    assert s["income_total"] == 0.0
    assert s["savings_rate"] is None
    assert any("No income" in w for w in s["warnings"])


def test_summary_low_savings_rate_warning():
    data = empty_budget()
    data["incomes"] = [{"name": "Job", "amount": 4000.0}]
    data["expenses"] = [{"name": "Life", "amount": 3800.0}]
    s = budget_summary(data)
    assert s["savings_rate"] == pytest.approx(0.05)
    assert any("below 10%" in w for w in s["warnings"])


def test_summary_single_expense_concentration_warning():
    data = empty_budget()
    data["incomes"] = [{"name": "Job", "amount": 3000.0}]
    data["expenses"] = [{"name": "Rent", "amount": 1200.0}]  # exactly 40%: no warn
    s = budget_summary(data)
    assert s["savings_rate"] == pytest.approx(1800.0 / 3000.0)
    assert not any("Single expense" in w for w in s["warnings"])
    data["expenses"] = [{"name": "Rent", "amount": 1300.0}]
    s = budget_summary(data)
    assert any("Single expense" in w for w in s["warnings"])


def test_corrupt_store_fails_loudly(tmp_path):
    db = tmp_path / "budget.json"
    db.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_budget(db)
    db.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        load_budget(db)
