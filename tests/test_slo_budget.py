"""Unit coverage for Stage 4 rolling error-budget decisions."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager, nullcontext
from datetime import date, timedelta
from typing import cast

import pytest
from psycopg import Connection
from services.worker import slo_budget
from services.worker.slo_budget import assess_sli, evaluate_error_budget, main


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


def test_cli_enforces_freeze_warning_and_break_glass_override(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """OpenSpec Stage 4 task 2.2: Error-budget exhaustion freezes deployments unless overridden."""

    class FakeSloConnection:
        def __init__(self, rows: list[tuple[object, ...]]) -> None:
            self._rows = rows

        def execute(self, query: str, params: tuple[object, ...]) -> FakeSloConnection:
            del query, params
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return self._rows

    seen_urls: list[str] = []

    def fake_connect(database_url: str) -> AbstractContextManager[Connection[tuple[object, ...]]]:
        seen_urls.append(database_url)
        return nullcontext(
            cast(
                Connection[tuple[object, ...]],
                FakeSloConnection(
                    [
                        ("check_in_prompt", 200, 198),
                        ("emergency_first_contact", 10, 9),
                    ]
                ),
            )
        )

    monkeypatch.setenv("SURESIGHT_SLO_DATABASE_URL", "postgresql://suresight_ro@localhost:5432/db")
    monkeypatch.setattr(slo_budget, "connect_worker_database", fake_connect)

    frozen_exit = main(["--as-of", "2026-12-10"])
    frozen_io = capsys.readouterr()
    payload = json.loads(frozen_io.out)
    assert frozen_exit == 1
    assert seen_urls == ["postgresql://suresight_ro@localhost:5432/db"]
    assert payload["frozen"] is True
    assert payload["warning"] is True
    assert "SLO warning" in frozen_io.err
    assert "Deployment frozen" in frozen_io.err

    whitespace_override_exit = main(["--as-of", "2026-12-10", "--override-reason", "   "])
    capsys.readouterr()
    assert whitespace_override_exit == 1

    override_exit = main(
        ["--as-of", "2026-12-10", "--override-reason", "hotfix: restore SMS gateway"]
    )
    override_io = capsys.readouterr()
    assert override_exit == 0
    assert "Break-glass override: hotfix: restore SMS gateway" in override_io.out

    def fake_healthy_connect(
        database_url: str,
    ) -> AbstractContextManager[Connection[tuple[object, ...]]]:
        del database_url
        return nullcontext(
            cast(
                Connection[tuple[object, ...]],
                FakeSloConnection(
                    [
                        ("check_in_prompt", 200, 200),
                        ("emergency_first_contact", 10, 10),
                    ]
                ),
            )
        )

    monkeypatch.setattr(slo_budget, "connect_worker_database", fake_healthy_connect)
    healthy_exit = main(["--as-of", "2026-12-10"])
    healthy_io = capsys.readouterr()
    healthy_payload = json.loads(healthy_io.out)
    assert healthy_exit == 0
    assert healthy_payload["frozen"] is False
    assert healthy_payload["warning"] is False
    assert healthy_io.err == ""
