"""Stage 4 §2.1 PR duration budget behavior."""

from __future__ import annotations

import io
import json
from zipfile import ZipFile

import pytest
from scripts.run_tier1_gate import artifact_duration, check_budget


def test_tier1_first_twenty_runs_use_six_minute_ceiling() -> None:
    check_budget(359.0, [30.0] * 18)

    with pytest.raises(RuntimeError, match="first-20-run fixed ceiling"):
        check_budget(361.0, [30.0] * 18)


def test_tier1_uses_p95_after_twenty_run_durations_exist() -> None:
    check_budget(299.0, [30.0] * 19)

    with pytest.raises(RuntimeError, match="last-20-run p95"):
        check_budget(300.0, [30.0] * 17 + [300.0] * 2)


def test_tier1_reads_gate_duration_from_the_ci_artifact() -> None:
    artifact = io.BytesIO()
    with ZipFile(artifact, "w") as archive:
        archive.writestr(
            "ci-metrics/tier1-gate.json",
            json.dumps({"gate": "tier1-pr", "duration_seconds": 330.0}),
        )

    assert artifact_duration(artifact.getvalue()) == 330.0
