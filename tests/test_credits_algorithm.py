"""Regression tests for the legacy credit-assignment semantics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.services.credits import calculate_student_credits


ROOT = Path(__file__).resolve().parents[1]


def normalize_numbers(value: Any) -> Any:
    """Treat legacy JSON ints and SQL REAL integral floats as equivalent."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [normalize_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: normalize_numbers(item) for key, item in value.items()}
    return value


def test_credit_assignment_preserves_legacy_semantics(database, seed_legacy_payload, minimal_payload):
    counts = seed_legacy_payload(minimal_payload)
    assert counts["entries"] == 3

    result = calculate_student_credits("1001")

    assert result["total_credits"] == 3
    assert result["total_required"] == 3
    assert result["total_qualified"] is True
    assert result["all_categories_qualified"] is False
    assert result["final_qualified"] is False
    assert result["category_status"]["思想品德"] == {
        "credits": 2,
        "required": 2,
        "qualified": True,
    }
    assert result["category_status"]["学业发展"] == {
        "credits": 1,
        "required": 1,
        "qualified": True,
    }
    assert [item["assigned_category"] for item in result["activities"]] == [
        "思想品德",
        "学业发展",
    ]


def test_student_without_entries(database, seed_legacy_payload, minimal_payload):
    seed_legacy_payload(minimal_payload)

    result = calculate_student_credits("1002")

    assert result["activities"] == []
    assert result["total_credits"] == 0
    assert result["final_qualified"] is False
    assert set(result["category_status"]) == {"思想品德", "学业发展", "文体活动"}


FIXTURES = ROOT / "tests/fixtures"
BASELINES = [pytest.param(FIXTURES / "minimal_legacy.json", FIXTURES / "minimal_legacy_expected.json", id="synthetic")]
private_baseline = ROOT / "var/golden/legacy_baseline.json"
if private_baseline.is_file():
    BASELINES.append(pytest.param(ROOT / "data.json", private_baseline, id="private"))


@pytest.mark.parametrize("source,baseline", BASELINES)
def test_legacy_credit_baseline(source, baseline, seed_legacy_payload):
    payload = json.loads(source.read_text(encoding="utf-8"))
    golden = json.loads(baseline.read_text(encoding="utf-8"))

    counts = seed_legacy_payload(payload)
    assert counts == golden["counts"]

    for student_id, expected in golden["direct_student_credits"].items():
        actual = calculate_student_credits(student_id)
        assert normalize_numbers(actual) == normalize_numbers(expected), student_id
