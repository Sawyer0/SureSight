"""Unit coverage for Stage 4 rolling error-budget decisions."""

from __future__ import annotations

from datetime import date, timedelta
from typing import cast

from psycopg import Connection
from services.worker.slo_budget import assess_sli, evaluate_error_budget


def test_check_in_freeze_requires_minimum_events_and_exhausted_budget() -> None:
    low_volume = assess_sli("check_in_prompt", total_count=100, good_count=98)
    one_bad = assess_sli("check_in_prompt", total_count=200, good_count=199)
    exhausted = assess_sli("check_in_prompt", total_count=200, good_count=198)
    exact_target = assess_sli("check_in_prompt", total_count=600, good_count=597)

    assert low_volume.warning and not low_volume.frozen
    assert one_bad.warning and not one_bad.frozen
    assert exhausted.frozen
    assert not exact_target.frozen


def test_emergency_freeze_has_two_failure_guard() -> None:
    one_bad = assess_sli("emergency_first_contact", total_count=10, good_count=9)
    repeated_failures = assess_sli("emergency_first_contact", total_count=10, good_count=8)

    assert one_bad.warning and not one_bad.frozen
    assert repeated_failures.frozen


def test_unknown_sli_and_impossible_counts_fail_loudly() -> None:
    try:
        assess_sli("unexpected", total_count=0, good_count=0)
    except ValueError as error:
        assert "not configured" in str(error)
    else:
        raise AssertionError("unknown SLI should fail")

    try:
        assess_sli("check_in_prompt", total_count=1, good_count=2)
    except ValueError as error:
        assert "invalid" in str(error)
    else:
        raise AssertionError("impossible event counts should fail")


def test_error_budget_queries_inclusive_rolling_30_day_window() -> None:
    class FakeConnection:
        def __init__(self) -> None:
            self.query: str | None = None
            self.params: tuple[object, ...] | None = None

        def execute(self, query: str, params: tuple[object, ...]) -> FakeConnection:
            self.query, self.params = query, params
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return [
                ("check_in_prompt", 200, 198),
                ("emergency_first_contact", 10, 9),
            ]

    connection = FakeConnection()
    as_of = date(2026, 12, 10)
    report = evaluate_error_budget(cast(Connection[tuple[object, ...]], connection), as_of)

    assert connection.params == (as_of - timedelta(days=29), as_of)
    assert connection.query is not None
    assert "window_date >= %s AND window_date <= %s" in connection.query
    assert report.window_start == as_of - timedelta(days=29)
    assert report.window_end == as_of
    assert report.frozen and report.warning
    assert [item.sli_name for item in report.slis] == [
        "check_in_prompt",
        "emergency_first_contact",
    ]
