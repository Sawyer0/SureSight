"""Stage 4 §2.1 PR duration budget behavior."""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from zipfile import ZipFile

import pytest
import scripts.run_tier1_gate as tier1_gate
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


def test_tier1_excludes_unavailable_prior_artifacts_from_history(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repository")
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.test")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_RUN_ID", "current")

    def workflow_runs(
        _api_url: str, _repository: str, _token: str, _current_run: str | None
    ) -> list[dict[str, object]]:
        return [{"id": 1}, {"id": 2}]

    monkeypatch.setattr(tier1_gate, "_workflow_runs", workflow_runs)

    def read_artifact(_api_url: str, _repository: str, _token: str, run_id: int) -> float:
        if run_id == 1:
            raise urllib.error.HTTPError(
                "https://api.github.test/artifact", 401, "Unauthorized", Message(), None
            )
        return 120.0

    monkeypatch.setattr(tier1_gate, "_run_artifact_duration", read_artifact)

    assert tier1_gate.previous_durations() == [120.0]
    assert "run 1 is unavailable (HTTP 401)" in capsys.readouterr().err
