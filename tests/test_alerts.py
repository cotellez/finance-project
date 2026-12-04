"""Tests for the price alert engine (fully offline, prices injected)."""

import pytest

from finance import alerts


def test_add_and_list(tmp_path):
    db = tmp_path / "alerts.json"
    a = alerts.add_alert("SPY", "above", 700.0, note="breakout", db_path=db)
    b = alerts.add_alert("JPM", "below", 330.0, db_path=db)
    assert a["id"] == 1 and b["id"] == 2
    active = alerts.list_alerts(db_path=db)
    assert [x["symbol"] for x in active] == ["SPY", "JPM"]


def test_add_validates_inputs(tmp_path):
    db = tmp_path / "alerts.json"
    with pytest.raises(ValueError, match="Direction must be"):
        alerts.add_alert("SPY", "sideways", 700.0, db_path=db)
    with pytest.raises(ValueError, match="finite number greater than zero"):
        alerts.add_alert("SPY", "above", -5.0, db_path=db)
    with pytest.raises(ValueError, match="Invalid symbol"):
        alerts.add_alert("BAD SYMBOL!", "above", 700.0, db_path=db)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        alerts.add_alert("SPY", "above", 700.0, expires="next tuesday", db_path=db)


def test_evaluate_alert_logic():
    assert alerts.evaluate_alert({"direction": "above", "price": 100.0}, 100.0) is True
    assert alerts.evaluate_alert({"direction": "above", "price": 100.0}, 99.99) is False
    assert alerts.evaluate_alert({"direction": "below", "price": 100.0}, 100.0) is True
    assert alerts.evaluate_alert({"direction": "below", "price": 100.0}, 100.01) is False


def test_check_triggers_and_persists(tmp_path):
    db = tmp_path / "alerts.json"
    alerts.add_alert("SPY", "above", 700.0, db_path=db)
    alerts.add_alert("JPM", "below", 330.0, db_path=db)

    res = alerts.check_alerts({"SPY": 705.0, "JPM": 340.0}, db_path=db, fetch=False)
    assert [t["symbol"] for t in res["triggered"]] == ["SPY"]
    assert res["triggered"][0]["triggered_price"] == 705.0
    assert res["errors"] == []

    # Triggered alert leaves the active set but stays in the store.
    assert [a["symbol"] for a in alerts.list_alerts(db_path=db)] == ["JPM"]
    assert [a["symbol"] for a in alerts.list_alerts(db_path=db, include_triggered=True)] == ["SPY", "JPM"]


def test_check_missing_price_records_error_keeps_alert(tmp_path):
    db = tmp_path / "alerts.json"
    alerts.add_alert("XOXO", "above", 10.0, db_path=db)
    res = alerts.check_alerts({}, db_path=db, fetch=False)
    assert len(res["errors"]) == 1
    assert res["errors"][0]["symbol"] == "XOXO"
    assert [a["symbol"] for a in alerts.list_alerts(db_path=db)] == ["XOXO"]


def test_check_drops_expired(tmp_path):
    db = tmp_path / "alerts.json"
    alerts.add_alert("SPY", "above", 700.0, expires="2020-01-01", db_path=db)
    res = alerts.check_alerts({"SPY": 705.0}, db_path=db, fetch=False)
    assert len(res["expired"]) == 1
    assert res["triggered"] == []
    assert alerts.load_alerts(db) == []


def test_remove_alert(tmp_path):
    db = tmp_path / "alerts.json"
    a = alerts.add_alert("SPY", "above", 700.0, db_path=db)
    removed = alerts.remove_alert(a["id"], db_path=db)
    assert removed["symbol"] == "SPY"
    assert alerts.load_alerts(db) == []
    assert alerts.remove_alert(999, db_path=db) is None
