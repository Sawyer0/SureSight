"""Fail-closed token reservations for external evaluation judge requests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, cast
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult


class EvaluationTokenCapExceeded(RuntimeError):
    """Raised before a judge inference when the reserved run budget is exhausted."""


class EvaluationTokenCountError(RuntimeError):
    """Raised when a judge prompt cannot be counted accurately before inference."""


@dataclass(frozen=True, slots=True)
class _TokenReservation:
    input_tokens: int
    output_token_limit: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_token_limit


@dataclass(frozen=True, slots=True)
class TokenUsageSnapshot:
    """Token amounts used or reserved by one staged evaluator invocation."""

    token_cap: int
    tokens_accounted: int
    input_tokens: int
    output_tokens: int
    output_tokens_reserved: int
    provider_usage_responses: int
    bounded_estimate_responses: int


class EvaluationTokenBudget(BaseCallbackHandler):
    """Reserve prompt and maximum completion tokens before every judge request.

    The prompt counter must use the provider's exact count API. A missing or
    failed count prevents model inference. Maximum completion tokens are
    reserved up front; provider usage replaces the reservation after the
    response when usage metadata is available.
    """

    raise_error = True

    def __init__(
        self,
        *,
        token_cap: int,
        max_output_tokens_per_request: int,
        count_input_tokens: Callable[[list[BaseMessage]], int],
    ) -> None:
        if token_cap < 1:
            raise ValueError("eval_max_tokens_per_run must be positive")
        if max_output_tokens_per_request < 1:
            raise ValueError("eval_max_output_tokens_per_judge must be positive")
        if max_output_tokens_per_request >= token_cap:
            raise ValueError("Per-judge output token limit must be below the run token cap")
        self._token_cap = token_cap
        self._max_output_tokens_per_request = max_output_tokens_per_request
        self._count_input_tokens = count_input_tokens
        self._lock = RLock()
        self._reservations: dict[UUID, _TokenReservation] = {}
        self._tokens_accounted = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._output_tokens_reserved = 0
        self._provider_usage_responses = 0
        self._bounded_estimate_responses = 0
        self._blocked = False
        self._overrun = False

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Reserve the full bounded request before the provider inference call."""
        del serialized, parent_run_id, tags, metadata, kwargs
        if not messages:
            raise EvaluationTokenCountError("Judge request had no countable prompt messages")
        output_reservation = self._max_output_tokens_per_request * len(messages)
        with self._lock:
            if self._blocked or self._tokens_accounted + self._reserved_tokens() >= self._token_cap:
                self._blocked = True
                raise EvaluationTokenCapExceeded("Staging evaluation token cap reached")
            if (
                output_reservation
                > self._token_cap - self._tokens_accounted - self._reserved_tokens()
            ):
                self._blocked = True
                raise EvaluationTokenCapExceeded("Staging evaluation token cap reached")

        try:
            prompt_tokens = sum(self._count_input_tokens(prompt) for prompt in messages)
        except Exception as error:
            with self._lock:
                self._blocked = True
            raise EvaluationTokenCountError(
                "Judge prompt token count failed; evaluation was stopped before inference"
            ) from error
        if prompt_tokens < 0:
            with self._lock:
                self._blocked = True
            raise EvaluationTokenCountError("Judge prompt token count must not be negative")

        reservation = _TokenReservation(prompt_tokens, output_reservation)
        with self._lock:
            remaining = self._token_cap - self._tokens_accounted - self._reserved_tokens()
            if self._blocked or reservation.total_tokens > remaining:
                self._blocked = True
                raise EvaluationTokenCapExceeded("Staging evaluation token cap reached")
            self._reservations[run_id] = reservation
            self._output_tokens_reserved += output_reservation

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Commit provider usage or the conservative request reservation."""
        del parent_run_id, tags, kwargs
        with self._lock:
            reservation = self._reservations.pop(run_id, None)
            if reservation is None:
                self._blocked = True
                raise EvaluationTokenCountError("Judge response had no token budget reservation")
            provider_usage = _provider_token_usage(response)
            if provider_usage is None:
                input_tokens = reservation.input_tokens
                output_tokens = reservation.output_token_limit
                accounted = reservation.total_tokens
                self._bounded_estimate_responses += 1
            else:
                input_tokens, output_tokens, accounted = provider_usage
                self._provider_usage_responses += 1
            self._output_tokens_reserved -= reservation.output_token_limit
            self._input_tokens += input_tokens
            self._output_tokens += output_tokens
            self._tokens_accounted += accounted
            if self._tokens_accounted + self._reserved_tokens() > self._token_cap:
                self._overrun = True

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Keep the full reservation after an inference error for fail-closed accounting."""
        del error, parent_run_id, tags, kwargs
        with self._lock:
            reservation = self._reservations.pop(run_id, None)
            if reservation is not None:
                self._output_tokens_reserved -= reservation.output_token_limit
                self._input_tokens += reservation.input_tokens
                self._output_tokens += reservation.output_token_limit
                self._tokens_accounted += reservation.total_tokens

    def assert_within_budget(self) -> None:
        """Fail the evaluation after LangSmith returns if any request was blocked or exceeded."""
        with self._lock:
            if self._blocked:
                raise EvaluationTokenCapExceeded("Staging evaluation stopped at its token cap")
            if self._overrun or self._tokens_accounted + self._reserved_tokens() > self._token_cap:
                raise EvaluationTokenCapExceeded("Staging evaluation exceeded its token cap")

    def snapshot(self) -> TokenUsageSnapshot:
        """Return non-secret token accounting for the evaluation summary."""
        with self._lock:
            return TokenUsageSnapshot(
                token_cap=self._token_cap,
                tokens_accounted=self._tokens_accounted + self._reserved_tokens(),
                input_tokens=self._input_tokens,
                output_tokens=self._output_tokens + self._reserved_tokens(),
                output_tokens_reserved=self._output_tokens_reserved,
                provider_usage_responses=self._provider_usage_responses,
                bounded_estimate_responses=self._bounded_estimate_responses,
            )

    def _reserved_tokens(self) -> int:
        return sum(reservation.total_tokens for reservation in self._reservations.values())


def _provider_token_usage(response: LLMResult) -> tuple[int, int, int] | None:
    input_tokens = 0
    output_tokens = 0
    observed = False
    for generations in response.generations:
        for generation in generations:
            message = getattr(generation, "message", None)
            usage = getattr(message, "usage_metadata", None)
            if not isinstance(usage, Mapping):
                continue
            typed_usage = cast(Mapping[str, object], usage)
            current_input = typed_usage.get("input_tokens")
            current_output = typed_usage.get("output_tokens")
            if not isinstance(current_input, int) or not isinstance(current_output, int):
                continue
            input_tokens += current_input
            output_tokens += current_output
            observed = True
    if not observed:
        return None
    return input_tokens, output_tokens, input_tokens + output_tokens


def estimated_usd_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    input_usd_per_million_tokens: float,
    output_usd_per_million_tokens: float,
) -> float:
    """Calculate estimated model cost separately from the token cap."""
    if min(input_tokens, output_tokens) < 0:
        raise ValueError("Token counts must not be negative")
    if min(input_usd_per_million_tokens, output_usd_per_million_tokens) < 0:
        raise ValueError("Configured token rates must not be negative")
    return (
        input_tokens * input_usd_per_million_tokens + output_tokens * output_usd_per_million_tokens
    ) / 1_000_000
