"""Tests for the read-only checkpoint inspection CLI requirement."""

from __future__ import annotations

import argparse
import logging

import pytest
from services.agent.inspect import (
    audit_reveal,
    run_cli,
    summarize_checkpoint_state,
    summarize_interrupts,
)


def test_checkpoint_inspection_state_summary_reports_shape_without_contents() -> None:
    summary = summarize_checkpoint_state(
        {"messages": ["private text", "more text"], "phase": "waiting"}
    )

    assert summary["message_count"] == 2
    assert summary["phase"] == {"type": "str"}
    assert "private text" not in str(summary)


def test_checkpoint_inspection_interrupt_summary_includes_elicitation_id() -> None:
    found = summarize_interrupts({"__interrupt__": [{"elicitation_id": "elicitation-01"}]})

    assert found == [{"elicitation_id": "elicitation-01"}]


@pytest.mark.asyncio
async def test_checkpoint_inspection_reveal_requires_environment_before_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SURESIGHT_INSPECT_ALLOW_REVEAL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://langgraph_ro@localhost/suresight")

    exit_code = await run_cli(
        argparse.Namespace(thread_id="thread-1", reveal=True, reason="triage")
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "SURESIGHT_INSPECT_ALLOW_REVEAL=1" in captured.err


@pytest.mark.asyncio
async def test_checkpoint_inspection_reveal_requires_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SURESIGHT_INSPECT_ALLOW_REVEAL", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://langgraph_ro@localhost/suresight")

    exit_code = await run_cli(argparse.Namespace(thread_id="thread-1", reveal=True, reason="  "))

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "--reason" in captured.err


def test_checkpoint_inspection_reveal_audit_excludes_checkpoint_payload(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("services.agent.inspect.getpass.getuser", lambda: "operator")
    with caplog.at_level(logging.INFO, logger="suresight.agent.inspect"):
        audit_reveal("thread-1", "triage stuck confirmation")

    record = caplog.records[-1]
    message = record.getMessage()
    assert '"os_user": "operator"' in message
    assert '"thread_id": "thread-1"' in message
    assert '"reason": "triage stuck confirmation"' in message
    assert '"timestamp":' in message
