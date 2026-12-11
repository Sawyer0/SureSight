"""Deterministic rolling error-budget deployment gate."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta

from psycopg import Connection
from services.worker.settings import SloBudgetSettings

from suresight_core.db.worker_connections import connect_worker_database

_SLI_POLICY: dict[str, tuple[float, float, int]] = {
    "check_in_prompt": (0.005, 0.004, 300),
    "emergency_first_contact": (0.01, 0.008, 60),
}


@dataclass(frozen=True)
class SliBudget:
    """One SLI's rolling-window counts and deployment decisions."""

    sli_name: str
    total_count: int
    good_count: int
    bad_count: int
    error_rate: float
    target: float
    warning: bool
    frozen: bool


@dataclass(frozen=True)
class ErrorBudgetReport:
    """Combined decision for all configured Stage 4 SLIs."""

    window_start: date
    window_end: date
    frozen: bool
    warning: bool
    slis: tuple[SliBudget, ...]


def assess_sli(sli_name: str, *, total_count: int, good_count: int) -> SliBudget:
    """Apply objective, warning, and low-volume freeze rules to aggregate counts."""
    policy = _SLI_POLICY.get(sli_name)
    if policy is None:
        raise ValueError("SLI name is not configured")
    if total_count < 0 or good_count < 0 or good_count > total_count:
        raise ValueError("SLI counts are invalid")
    target_error_rate, warning_error_rate, _ = policy
    bad_count = total_count - good_count
    error_rate = bad_count / total_count if total_count else 0.0
    enough_volume = sli_name != "check_in_prompt" or total_count >= 200
    frozen = enough_volume and bad_count >= 2 and error_rate > target_error_rate
    return SliBudget(
        sli_name=sli_name,
        total_count=total_count,
        good_count=good_count,
        bad_count=bad_count,
        error_rate=error_rate,
        target=1 - target_error_rate,
        warning=total_count > 0 and error_rate > warning_error_rate,
        frozen=frozen,
    )


def evaluate_error_budget(
    connection: Connection[tuple[object, ...]], as_of: date
) -> ErrorBudgetReport:
    """Assess both SLIs across the inclusive 30-day window ending at ``as_of``."""
    window_start = as_of - timedelta(days=29)
    rows = connection.execute(
        """SELECT sli_name,
                  count(*) AS total_count,
                  count(*) FILTER (
                      WHERE outcome = 'good'
                        AND latency_seconds IS NOT NULL
                        AND latency_seconds <= CASE sli_name
                            WHEN 'check_in_prompt' THEN 300
                            WHEN 'emergency_first_contact' THEN 60
                        END
                  ) AS good_count
           FROM app.slo_evaluations
           WHERE window_date >= %s AND window_date <= %s
           GROUP BY sli_name""",
        (window_start, as_of),
    ).fetchall()
    counts: dict[str, tuple[int, int]] = {}
    for row in rows:
        if (
            len(row) != 3
            or not isinstance(row[0], str)
            or not isinstance(row[1], int)
            or not isinstance(row[2], int)
        ):
            raise RuntimeError("Postgres returned invalid SLO aggregate counts")
        counts[row[0]] = row[1], row[2]
    slis = tuple(
        assess_sli(
            name, total_count=counts.get(name, (0, 0))[0], good_count=counts.get(name, (0, 0))[1]
        )
        for name in _SLI_POLICY
    )
    return ErrorBudgetReport(
        window_start=window_start,
        window_end=as_of,
        frozen=any(sli.frozen for sli in slis),
        warning=any(sli.warning for sli in slis),
        slis=slis,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check SureSight's rolling SLO error budgets")
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=datetime.now(UTC).date(),
        help="Inclusive final window date in ISO format (default: current UTC date)",
    )
    parser.add_argument(
        "--override-reason",
        help="Required to pass the gate during a freeze; printed for CI audit logs",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the database-backed gate and return its process status."""
    args = _parse_args(argv)
    settings = SloBudgetSettings()  # pyright: ignore[reportCallIssue]  # Required env setting.
    with connect_worker_database(settings.database_url) as connection:
        report = evaluate_error_budget(connection, args.as_of)
    print(json.dumps(asdict(report), default=str, sort_keys=True))
    if report.warning:
        print("SLO warning: rolling error budget has exceeded 80% consumption", file=sys.stderr)
    if report.frozen and not (
        isinstance(args.override_reason, str) and args.override_reason.strip()
    ):
        print(
            "Deployment frozen: provide --override-reason for a logged break-glass bypass",
            file=sys.stderr,
        )
        return 1
    if report.frozen:
        print(f"Break-glass override: {args.override_reason.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
