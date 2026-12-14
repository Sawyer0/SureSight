"""Validation for the Tier 1 runner's scoped Pyright override."""

from __future__ import annotations

import json

import pytest
from scripts.run_tier1_gate import _pyright_command  # pyright: ignore[reportPrivateUsage]


def test_pyright_defaults_to_repository_wide_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SURESIGHT_TIER1_PYRIGHT_FILES", raising=False)

    assert _pyright_command() == ["uv", "run", "pyright"]


def test_pyright_accepts_only_valid_repository_python_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SURESIGHT_TIER1_PYRIGHT_FILES",
        json.dumps(["services/api/routes/account.py", "services/api/alexa_intents.py"]),
    )

    assert _pyright_command() == [
        "uv",
        "run",
        "pyright",
        "services/api/routes/account.py",
        "services/api/alexa_intents.py",
    ]


@pytest.mark.parametrize("value", ["not-json", '["README.md"]', '["../outside.py"]'])
def test_pyright_rejects_invalid_scoped_targets(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("SURESIGHT_TIER1_PYRIGHT_FILES", value)

    with pytest.raises(RuntimeError, match="SURESIGHT_TIER1_PYRIGHT_FILES"):
        _pyright_command()


def test_pyright_accepts_empty_scope_as_no_changed_production_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SURESIGHT_TIER1_PYRIGHT_FILES", "[]")

    assert _pyright_command() == []
