"""Redacted LangSmith tracing configuration for agent runs."""

from __future__ import annotations

import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import cast
from uuid import UUID

from langsmith import Client, tracing_context  # pyright: ignore[reportUnknownVariableType]  # The installed LangSmith stub exposes Any in tracing metadata.
from langsmith.anonymizer import StringNodeRule, create_secret_anonymizer
from services.agent.settings import Settings

from suresight_core.redaction import redact_sensitive_data

_REDACTED = "[REDACTED]"
_REDACTION_RULES = [
    StringNodeRule(
        pattern=re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
        replace=_REDACTED,
    ),
    StringNodeRule(
        pattern=re.compile(r"(?<!\w)(?:\+?\d[\d .()\-]{7,}\d)(?!\w)"),
        replace=_REDACTED,
    ),
    StringNodeRule(
        pattern=re.compile(r"\b[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        replace="[REDACTED_JWT]",
    ),
    StringNodeRule(
        pattern=re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{128,}={0,2}(?![A-Za-z0-9+/])"),
        replace="[REDACTED_BASE64]",
    ),
    StringNodeRule(
        pattern=re.compile(
            r"\b[A-Z][a-z]{1,40}(?:[-'][A-Z]?[a-z]+)?\s+"
            r"[A-Z][a-z]{1,40}(?:[-'][A-Z]?[a-z]+)?\b"
        ),
        replace="[REDACTED_NAME]",
    ),
    StringNodeRule(
        pattern=re.compile(
            r"\b\d{1,6}\s+(?:[NSEW]\.\s+)?(?:[A-Za-z0-9.'-]+\s+){1,5}"
            r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|"
            r"Court|Ct|Circle|Cir|Way|Parkway|Pkwy)\.?\b",
            re.IGNORECASE,
        ),
        replace="[REDACTED_ADDRESS]",
    ),
]


def create_agent_anonymizer() -> Callable[[dict[str, object]], dict[str, object]]:
    """Build the client-side LangSmith anonymizer used for each traced run."""
    anonymize_secrets = create_secret_anonymizer(extra_rules=_REDACTION_RULES)

    def anonymize(payload: dict[str, object]) -> dict[str, object]:
        shared_redaction = redact_sensitive_data(payload)
        return cast(dict[str, object], anonymize_secrets(shared_redaction))

    return anonymize


@contextmanager
def agent_trace_context(
    settings: Settings,
    request_id: str,
    *,
    trace_id: str | None = None,
    langsmith_run_id: UUID | None = None,
) -> Generator[None, None, None]:
    """Trace one run with client-side secret, PII, token, and image redaction."""
    if not settings.langsmith_tracing:
        with tracing_context(enabled=False):
            yield
        return

    client = Client(anonymizer=create_agent_anonymizer())
    metadata: dict[str, object] = {"request_id": request_id}
    if trace_id is not None:
        metadata["trace_id"] = trace_id
    if langsmith_run_id is not None:
        metadata["langsmith_run_id"] = str(langsmith_run_id)
    with tracing_context(
        enabled=True,
        project_name=settings.langsmith_project_name,
        client=client,
        metadata=metadata,
    ):
        yield
