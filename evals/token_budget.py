"""Fail-closed token reservations for external evaluation judge requests."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult


class EvaluationTokenCapExceeded(RuntimeError):
    """Raised before a judge inference when the reserved run budget is exhausted."""


class EvaluationTokenCountError(RuntimeError):
    """Raised when a judge prompt cannot be counted accurately before inference."""


@dataclass(frozen=True, slots=True)
class ImageTokenLimits:
    """Configured image limits for one judge model family."""

    max_edge_px: int
    max_tokens: int

    def __post_init__(self) -> None:
        if self.max_edge_px < 1 or self.max_tokens < 1:
            raise ValueError("Image edge and token limits must be positive")


STANDARD_CLAUDE_IMAGE_LIMITS = ImageTokenLimits(max_edge_px=1_568, max_tokens=1_568)
HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS = ImageTokenLimits(max_edge_px=2_576, max_tokens=4_784)
MODEL_IMAGE_TOKEN_LIMITS: tuple[tuple[str, ImageTokenLimits], ...] = (
    ("anthropic.claude-3-", STANDARD_CLAUDE_IMAGE_LIMITS),
    ("anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("us.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("ca.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("eu.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("au.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("jp.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
    ("global.anthropic.claude-haiku-5-5", HIGH_RESOLUTION_CLAUDE_IMAGE_LIMITS),
)


def image_limits_for_model(model_name: str) -> ImageTokenLimits | None:
    """Resolve configured Claude image limits; unknown model families fail closed."""
    normalized_name = model_name.lower()
    return next(
        (
            limits
            for supported_prefix, limits in MODEL_IMAGE_TOKEN_LIMITS
            if normalized_name.startswith(supported_prefix)
        ),
        None,
    )


def estimate_judge_input_tokens(
    messages: list[BaseMessage],
    *,
    model_name: str,
    tool_schemas: object = None,
) -> int:
    """Estimate text, tool-schema, and image input tokens with a 15% margin."""
    text_characters = sum(_message_text_characters(message) for message in messages)
    if tool_schemas is not None:
        try:
            serialized_schemas = json.dumps(
                tool_schemas, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        except (TypeError, ValueError) as error:
            raise EvaluationTokenCountError(
                "Judge tool schemas could not be serialized for token estimation"
            ) from error
        text_characters += len(serialized_schemas)

    image_blocks = [block for message in messages for block in _message_image_blocks(message)]
    image_tokens = 0
    if image_blocks:
        image_limits = image_limits_for_model(model_name)
        if image_limits is None:
            raise EvaluationTokenCountError(
                f"No image token limits are configured for judge model {model_name!r}"
            )
        image_tokens = sum(_estimate_image_tokens(block, image_limits) for block in image_blocks)

    estimated_text_tokens = math.ceil(text_characters / 3)
    return math.ceil((estimated_text_tokens + image_tokens) * 1.15)


def _message_text_characters(message: BaseMessage) -> int:
    content = message.content
    if isinstance(content, str):
        return len(content)
    characters = 0
    for item in cast(list[object], content):
        if isinstance(item, str):
            characters += len(item)
        elif isinstance(item, Mapping):
            block = cast(Mapping[str, object], item)
            if _is_image_block(block):
                continue
            text_value = block.get("text")
            if isinstance(text_value, str):
                characters += len(text_value)
            else:
                raise EvaluationTokenCountError("Judge text block has no text value")
        else:
            raise EvaluationTokenCountError("Judge message content has an unsupported block")
    return characters


def _message_image_blocks(message: BaseMessage) -> list[Mapping[str, object]]:
    if isinstance(message.content, str):
        return []
    return [
        cast(Mapping[str, object], item)
        for item in cast(list[object], message.content)
        if isinstance(item, Mapping) and _is_image_block(cast(Mapping[str, object], item))
    ]


def _is_image_block(block: Mapping[str, object]) -> bool:
    return block.get("type") in {"image", "image_url", "input_image"}


def _estimate_image_tokens(block: Mapping[str, object], limits: ImageTokenLimits) -> int:
    _validate_image_source(block)
    width, height = _image_dimensions(block)
    if width is None and height is None:
        return limits.max_tokens
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or not isinstance(height, int)
        or isinstance(height, bool)
        or width < 1
        or height < 1
    ):
        raise EvaluationTokenCountError("Judge image dimensions must be positive integers")

    scale = min(1.0, limits.max_edge_px / max(width, height))
    scaled_width = max(1, round(width * scale))
    scaled_height = max(1, round(height * scale))
    return min(limits.max_tokens, math.ceil(scaled_width * scaled_height / 750))


def _validate_image_source(block: Mapping[str, object]) -> None:
    block_type = block.get("type")
    if block_type == "image_url":
        image_url = block.get("image_url")
        if not isinstance(image_url, (str, Mapping)):
            raise EvaluationTokenCountError("Judge image_url block is malformed")
        if isinstance(image_url, Mapping):
            image_url_mapping = cast(Mapping[str, object], image_url)
            if not isinstance(image_url_mapping.get("url"), str):
                raise EvaluationTokenCountError("Judge image_url block has no URL")
    elif block_type == "input_image" and not isinstance(block.get("image_url"), str):
        raise EvaluationTokenCountError("Judge input_image block has no image URL")

    if block_type == "image" and not any(
        key in block for key in ("source", "data", "url", "image_url")
    ):
        raise EvaluationTokenCountError("Judge image block has no image source")


def _image_dimensions(block: Mapping[str, object]) -> tuple[object, object]:
    block_type = block.get("type")
    width = block.get("width")
    height = block.get("height")
    if width is None and height is None and block_type == "image_url":
        nested_image = block.get("image_url")
        if isinstance(nested_image, Mapping):
            image_url_mapping = cast(Mapping[str, object], nested_image)
            width = image_url_mapping.get("width")
            height = image_url_mapping.get("height")
    return width, height


@dataclass(frozen=True, slots=True)
class _TokenReservation:
    input_tokens: int
    output_token_limit: int
    image_count: int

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


class EvaluationTokenBudget(AsyncCallbackHandler):
    """Reserve prompt and maximum completion tokens before every judge request.

    Prompts are estimated locally before inference. Maximum completion tokens
    are reserved up front; provider usage replaces the reservation after the
    response when usage metadata is available.
    """

    raise_error = True

    def __init__(
        self,
        *,
        token_cap: int,
        max_output_tokens_per_request: int,
        model_name: str,
    ) -> None:
        if token_cap < 1:
            raise ValueError("eval_max_tokens_per_run must be positive")
        if max_output_tokens_per_request < 1:
            raise ValueError("eval_max_output_tokens_per_judge must be positive")
        if max_output_tokens_per_request >= token_cap:
            raise ValueError("Per-judge output token limit must be below the run token cap")
        self._token_cap = token_cap
        self._max_output_tokens_per_request = max_output_tokens_per_request
        self._model_name = model_name
        self._lock = asyncio.Lock()
        self._reservations: dict[UUID, _TokenReservation] = {}
        self._tokens_accounted = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._output_tokens_reserved = 0
        self._provider_usage_responses = 0
        self._bounded_estimate_responses = 0
        self._blocked = False
        self._overrun = False

    async def on_chat_model_start(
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
        del serialized, parent_run_id, tags, metadata
        if not messages:
            async with self._lock:
                self._blocked = True
            raise EvaluationTokenCountError("Judge request had no countable prompt messages")
        try:
            tool_schemas = _extract_tool_schemas(kwargs)
            prompt_tokens = sum(
                estimate_judge_input_tokens(
                    prompt, model_name=self._model_name, tool_schemas=tool_schemas
                )
                for prompt in messages
            )
            image_count = sum(
                len(_message_image_blocks(message)) for prompt in messages for message in prompt
            )
        except EvaluationTokenCountError:
            async with self._lock:
                self._blocked = True
            raise
        output_reservation = self._max_output_tokens_per_request * len(messages)
        reservation = _TokenReservation(prompt_tokens, output_reservation, image_count)
        async with self._lock:
            remaining = self._token_cap - self._tokens_accounted - self._reserved_tokens()
            if self._blocked or reservation.total_tokens > remaining:
                self._blocked = True
                raise EvaluationTokenCapExceeded("Staging evaluation token cap reached")
            self._reservations[run_id] = reservation
            self._output_tokens_reserved += output_reservation

    async def on_llm_end(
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
        async with self._lock:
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
                self._blocked = True
                logging.getLogger(__name__).error(
                    "Judge usage metadata is missing or invalid; retaining full reservation",
                    extra={
                        "estimated_input_tokens": reservation.input_tokens,
                        "actual_input_tokens": None,
                        "actual_output_tokens": None,
                        "input_estimate_ratio": None,
                        "image_count": reservation.image_count,
                        "usage_metadata_missing": True,
                    },
                )
            else:
                input_tokens, output_tokens, accounted = provider_usage
                self._provider_usage_responses += 1
            self._output_tokens_reserved -= reservation.output_token_limit
            self._input_tokens += input_tokens
            self._output_tokens += output_tokens
            self._tokens_accounted += accounted
            if self._tokens_accounted >= self._token_cap:
                self._blocked = True
            if self._tokens_accounted + self._reserved_tokens() > self._token_cap:
                self._overrun = True
            if provider_usage is not None:
                logging.getLogger(__name__).info(
                    "Judge token usage settled",
                    extra={
                        "estimated_input_tokens": reservation.input_tokens,
                        "actual_input_tokens": input_tokens,
                        "actual_output_tokens": output_tokens,
                        "input_estimate_ratio": (
                            input_tokens / reservation.input_tokens
                            if reservation.input_tokens
                            else None
                        ),
                        "image_count": reservation.image_count,
                        "usage_metadata_missing": False,
                    },
                )

    async def on_llm_error(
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
        async with self._lock:
            reservation = self._reservations.pop(run_id, None)
            if reservation is not None:
                self._output_tokens_reserved -= reservation.output_token_limit
                self._input_tokens += reservation.input_tokens
                self._output_tokens += reservation.output_token_limit
                self._tokens_accounted += reservation.total_tokens

    async def assert_within_budget(self) -> None:
        """Fail the evaluation after LangSmith returns if any request was blocked or exceeded."""
        async with self._lock:
            if self._blocked:
                raise EvaluationTokenCapExceeded("Staging evaluation stopped at its token cap")
            if self._overrun or self._tokens_accounted + self._reserved_tokens() > self._token_cap:
                raise EvaluationTokenCapExceeded("Staging evaluation exceeded its token cap")

    async def snapshot(self) -> TokenUsageSnapshot:
        """Return non-secret token accounting for the evaluation summary."""
        async with self._lock:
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
            if (
                not isinstance(current_input, int)
                or isinstance(current_input, bool)
                or not isinstance(current_output, int)
                or isinstance(current_output, bool)
                or current_input < 0
                or current_output < 0
            ):
                continue
            input_tokens += current_input
            output_tokens += current_output
            observed = True
    if not observed:
        return None
    return input_tokens, output_tokens, input_tokens + output_tokens


def _extract_tool_schemas(values: Mapping[str, object]) -> object | None:
    """Extract tool declarations passed through model callback invocation kwargs."""
    schemas: list[object] = []
    pending: list[object] = list(values.values())
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, Mapping):
            identity = id(cast(object, value))
            if identity in visited:
                continue
            visited.add(identity)
            mapping = cast(Mapping[str, object], value)
            for key, nested_value in mapping.items():
                if key in {"tools", "tool_schemas"}:
                    if not isinstance(nested_value, list):
                        raise EvaluationTokenCountError("Judge tool schemas must be a list")
                    schemas.extend(cast(list[object], nested_value))
                else:
                    pending.append(nested_value)
        elif isinstance(value, (list, tuple)):
            pending.extend(cast(list[object] | tuple[object, ...], value))
    return schemas or None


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
