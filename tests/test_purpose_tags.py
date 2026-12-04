"""Offline tests for deterministic purpose tags and actionability."""

import pytest

from finance.purpose_tags import (
    assess_actionability,
    normalize_yield_pct,
    tag_asset,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (0.032, 3.2),
        (3.2, 3.2),
        ("2.5", 2.5),
        (0.5, 0.5),   # sub-1% yield served as percent: never 50%
        (1.0, 1.0),
        (0.25, 25.0),
        (0.0, 0.0),
        (-1.0, None),
        (None, None),
        ("bad", None),
    ],
)
def test_normalize_yield_pct(raw, expected):
    got = normalize_yield_pct(raw)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected)


def test_sub_one_percent_yield_cannot_gift_a_safety_tag():
    # beta 0.5 would qualify; a 0.5% yield must NOT be read as 50%.
    assert tag_asset({"beta": 0.5, "dividendYield": 0.5}) == []


def test_tag_rules_are_deterministic_and_multi_tag():
    tags = tag_asset(
        {
            "trailingPE": 12.0,
            "dividendYield": 0.03,
            "beta": 0.5,
            "earningsGrowth": 0.2,
            "returnOnEquity": 0.2,
            "pegRatio": 1.0,
        }
    )
    assert tags == ["value", "wealth", "safety"]


def test_actionability_reasons_are_machine_readable():
    assert assess_actionability([], 10.0, 4.0)["reasons"] == ["no_purpose_tag"]
    assert assess_actionability(["wealth"], None, 4.0)["reasons"] == [
        "expected_return_unavailable"
    ]
    verdict = assess_actionability(["wealth"], 3.0, 4.0)
    assert verdict["actionable"] is False
    assert verdict["reasons"] == ["below_hurdle_4pct"]
    assert assess_actionability(["wealth"], 5.0, 4.0)["actionable"] is True
