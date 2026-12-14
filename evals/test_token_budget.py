"""Stage 4 §2.3 fail-closed staged LLM evaluation token accounting."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from typing import Any, cast
from uuid import uuid4

import pytest
from evals.langsmith_runner import EvaluationSettings, build_capped_judge, evaluators
from evals.token_budget import (
    EvaluationTokenBudget,
    EvaluationTokenCapExceeded,
    EvaluationTokenCountError,
    estimate_judge_input_tokens,
    estimated_usd_cost,
    image_limits_for_model,
)
from langchain_core.callbacks.manager import AsyncCallbackManager
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from pydantic import ValidationError


def _usage_result(input_tokens: int, output_tokens: int) -> LLMResult:
    return LLMResult(
        generations=[
            [
                ChatGeneration(
                    message=AIMessage(
                        content="pass",
                        usage_metadata={
                            "input_tokens": input_tokens,
                            "output_tokens": output_tokens,
                            "total_tokens": input_tokens + output_tokens,
                        },
                    )
                )
            ]
        ]
    )


def _message_batch(message: BaseMessage) -> list[list[BaseMessage]]:
    return [[message]]


@pytest.mark.asyncio
async def test_budget_reserves_before_call_and_reconciles_provider_usage() -> None:
    """Reserve output up front and settle lower actual usage for the token-budget requirement."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-reserve-estimated-usage-before-inference)  # noqa: E501
    budget = EvaluationTokenBudget(
        token_cap=20,
        max_output_tokens_per_request=6,
        model_name="anthropic.claude-3-5-sonnet",
    )
    request_id = uuid4()
    await budget.on_chat_model_start(
        {}, _message_batch(HumanMessage(content="grade this")), run_id=request_id
    )

    reserved = await budget.snapshot()
    assert reserved.tokens_accounted == 11
    assert reserved.output_tokens_reserved == 6

    await budget.on_llm_end(_usage_result(5, 3), run_id=request_id)
    result = await budget.snapshot()
    assert result.tokens_accounted == 8
    assert result.input_tokens == 5
    assert result.output_tokens == 3
    assert result.provider_usage_responses == 1
    assert result.bounded_estimate_responses == 0
    await budget.assert_within_budget()


@pytest.mark.asyncio
async def test_budget_blocks_before_inference_when_prompt_plus_output_would_exceed_cap() -> None:
    """Refuse reservations over cap per evaluation-judge-token-budget/Reserve estimated usage."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-reserve-estimated-usage-before-inference)  # noqa: E501
    budget = EvaluationTokenBudget(
        token_cap=10,
        max_output_tokens_per_request=8,
        model_name="anthropic.claude-3-5-sonnet",
    )
    with pytest.raises(EvaluationTokenCapExceeded, match="token cap"):
        await budget.on_chat_model_start(
            {}, _message_batch(HumanMessage(content="grade")), run_id=uuid4()
        )

    assert (await budget.snapshot()).tokens_accounted == 0
    with pytest.raises(EvaluationTokenCapExceeded, match="stopped at its token cap"):
        await budget.assert_within_budget()


def test_correctness_evaluator_uses_async_callback_dispatch() -> None:
    """The correctness judge must await async budget admission callbacks."""
    correctness_judge = evaluators(cast(BaseChatModel, object()))[2]

    assert inspect.iscoroutinefunction(correctness_judge)


@pytest.mark.asyncio
async def test_async_callback_manager_propagates_rejected_token_reservation() -> None:
    """Async model admission fails before inference when the token cap is full."""
    budget = EvaluationTokenBudget(
        token_cap=10,
        max_output_tokens_per_request=8,
        model_name="anthropic.claude-3-5-sonnet",
    )
    manager = AsyncCallbackManager(handlers=[budget])

    with pytest.raises(EvaluationTokenCapExceeded, match="token cap"):
        await manager.on_chat_model_start(
            {}, _message_batch(HumanMessage(content="grade")), run_id=uuid4()
        )


@pytest.mark.asyncio
async def test_budget_uses_full_reservation_when_provider_usage_is_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retain the reservation and stop after missing provider usage."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-settle-reservations-to-provider-usage)  # noqa: E501
    caplog.set_level(logging.ERROR)
    budget = EvaluationTokenBudget(
        token_cap=20,
        max_output_tokens_per_request=5,
        model_name="anthropic.claude-3-5-sonnet",
    )
    request_id = uuid4()
    await budget.on_chat_model_start(
        {}, _message_batch(HumanMessage(content="grade")), run_id=request_id
    )
    await budget.on_llm_end(LLMResult(generations=[[]]), run_id=request_id)

    snapshot = await budget.snapshot()
    assert snapshot.tokens_accounted == 8
    assert snapshot.input_tokens == 3
    assert snapshot.output_tokens == 5
    assert snapshot.bounded_estimate_responses == 1
    assert any(
        record.getMessage()
        == "Judge usage metadata is missing or invalid; retaining full reservation"
        and record.__dict__["usage_metadata_missing"] is True
        for record in caplog.records
    )
    with pytest.raises(EvaluationTokenCapExceeded, match="stopped at its token cap"):
        await budget.assert_within_budget()


@pytest.mark.asyncio
async def test_concurrent_reservations_admit_only_one_request_that_fits() -> None:
    """Count all active reservations atomically."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-reserve-estimated-usage-before-inference)  # noqa: E501
    budget = EvaluationTokenBudget(
        token_cap=10,
        max_output_tokens_per_request=4,
        model_name="anthropic.claude-3-5-sonnet",
    )
    prompts = _message_batch(HumanMessage(content="x"))
    outcomes = await asyncio.gather(
        budget.on_chat_model_start({}, prompts, run_id=uuid4()),
        budget.on_chat_model_start({}, prompts, run_id=uuid4()),
        return_exceptions=True,
    )

    assert sum(not isinstance(outcome, BaseException) for outcome in outcomes) == 1
    snapshot = await budget.snapshot()
    assert snapshot.output_tokens_reserved == 4
    assert snapshot.tokens_accounted == 6


@pytest.mark.asyncio
async def test_tool_schemas_from_invocation_kwargs_are_in_the_reservation() -> None:
    """Count callback tool declarations in each request estimate."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    budget = EvaluationTokenBudget(
        token_cap=1_000,
        max_output_tokens_per_request=10,
        model_name="anthropic.claude-3-5-sonnet",
    )
    prompt: list[BaseMessage] = [HumanMessage(content="prompt")]
    schemas = [{"name": "inspect", "parameters": {"type": "object"}}]
    request_id = uuid4()
    await budget.on_chat_model_start(
        {}, [prompt], run_id=request_id, invocation_params={"tools": schemas}
    )

    expected_input = estimate_judge_input_tokens(
        prompt, model_name="anthropic.claude-3-5-sonnet", tool_schemas=schemas
    )
    assert (await budget.snapshot()).tokens_accounted == expected_input + 10


@pytest.mark.asyncio
async def test_actual_underestimate_crossing_cap_blocks_later_requests() -> None:
    """Charge provider under-count and block at the exact cap."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-fail-the-evaluation-when-budget-is-exhausted)  # noqa: E501
    budget = EvaluationTokenBudget(
        token_cap=10,
        max_output_tokens_per_request=3,
        model_name="anthropic.claude-3-5-sonnet",
    )
    request_id = uuid4()
    await budget.on_chat_model_start(
        {}, _message_batch(HumanMessage(content="x")), run_id=request_id
    )
    await budget.on_llm_end(_usage_result(9, 2), run_id=request_id)

    assert (await budget.snapshot()).tokens_accounted == 11
    with pytest.raises(EvaluationTokenCapExceeded, match="token cap"):
        await budget.on_chat_model_start(
            {}, _message_batch(HumanMessage(content="later")), run_id=uuid4()
        )


@pytest.mark.asyncio
async def test_image_call_logs_prompt_free_estimate_actual_ratio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log image estimates and provider usage for the token-budget requirement."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-log-per-call-estimate-and-actual-usage)  # noqa: E501
    caplog.set_level(logging.INFO)
    budget = EvaluationTokenBudget(
        token_cap=3_000,
        max_output_tokens_per_request=10,
        model_name="anthropic.claude-3-5-sonnet",
    )
    message = HumanMessage(
        content=[
            {
                "type": "image_url",
                "image_url": {"url": "https://image.invalid/sensitive-frame"},
            }
        ]
    )
    request_id = uuid4()
    await budget.on_chat_model_start({}, _message_batch(message), run_id=request_id)
    await budget.on_llm_end(_usage_result(1_200, 4), run_id=request_id)

    record = next(
        record for record in caplog.records if record.getMessage() == "Judge token usage settled"
    )
    attributes = record.__dict__
    assert attributes["estimated_input_tokens"] == 1_804
    assert attributes["actual_input_tokens"] == 1_200
    assert attributes["actual_output_tokens"] == 4
    assert attributes["input_estimate_ratio"] == 1_200 / 1_804
    assert attributes["image_count"] == 1
    assert "sensitive-frame" not in record.getMessage()
    assert all("sensitive-frame" not in repr(value) for value in attributes.values())


def test_cost_estimate_uses_separate_configured_input_and_output_rates() -> None:
    assert (
        estimated_usd_cost(
            input_tokens=1_000,
            output_tokens=500,
            input_usd_per_million_tokens=3.0,
            output_usd_per_million_tokens=15.0,
        )
        == 0.0105
    )


def test_local_estimate_counts_text_and_canonical_tool_schemas_with_margin() -> None:
    """Estimate message text and canonical tool schemas."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    message: list[BaseMessage] = [HumanMessage(content="hello")]
    schema = {"name": "inspect", "parameters": {"type": "object"}}

    assert (
        estimate_judge_input_tokens(
            message, model_name="anthropic.claude-3-5-sonnet", tool_schemas=[schema]
        )
        == 22
    )


def test_local_estimate_uses_model_image_cap_for_unknown_dimensions() -> None:
    """Use unknown-dimension caps per the evaluation-judge-token-budget estimate requirement."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    message: list[BaseMessage] = [
        HumanMessage(
            content=[{"type": "image_url", "image_url": {"url": "https://image.invalid/frame"}}]
        )
    ]

    assert estimate_judge_input_tokens(message, model_name="anthropic.claude-haiku-5-5") == 5_502


def test_image_limits_use_only_explicitly_configured_model_prefixes() -> None:
    """Resolve configured Claude prefixes and reject unconfigured image models."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    standard_limits = image_limits_for_model("anthropic.claude-3-5-sonnet-20241022-v2:0")
    high_resolution_limits = image_limits_for_model("global.anthropic.claude-haiku-5-5")
    assert standard_limits is not None
    assert standard_limits.max_edge_px == 1_568
    assert standard_limits.max_tokens == 1_568
    assert high_resolution_limits is not None
    assert high_resolution_limits.max_edge_px == 2_576
    assert high_resolution_limits.max_tokens == 4_784
    assert image_limits_for_model("anthropic.claude-opus-4-6") is None
    assert image_limits_for_model("anthropic.claude-opus-4-7") is None
    assert image_limits_for_model("us.anthropic.claude-haiku-5-5") == high_resolution_limits
    assert image_limits_for_model("vendor.unknown-model") is None


def test_local_estimate_scales_known_images_then_applies_pixel_formula_and_cap() -> None:
    """Scale and cap images per evaluation-judge-token-budget/Estimate judge input tokens."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    image: list[BaseMessage] = [
        HumanMessage(
            content=[
                {
                    "type": "image",
                    "source": {"type": "base64", "data": "encoded"},
                    "width": 3_840,
                    "height": 2_160,
                }
            ]
        )
    ]
    unknown_model_image: list[BaseMessage] = [
        HumanMessage(
            content=[
                {
                    "type": "image",
                    "source": {"type": "base64", "data": "encoded"},
                    "width": 100_000,
                    "height": 100_000,
                }
            ]
        )
    ]
    panorama_image: list[BaseMessage] = [
        HumanMessage(
            content=[
                {
                    "type": "image",
                    "source": {"type": "base64", "data": "encoded"},
                    "width": 4_000,
                    "height": 1_000,
                }
            ]
        )
    ]

    assert estimate_judge_input_tokens(
        image, model_name="anthropic.claude-3-5-sonnet"
    ) == math.ceil(1_568 * 1.15)
    assert estimate_judge_input_tokens(
        unknown_model_image, model_name="anthropic.claude-haiku-5-5"
    ) == math.ceil(4_784 * 1.15)
    assert estimate_judge_input_tokens(
        panorama_image, model_name="anthropic.claude-3-5-sonnet"
    ) == math.ceil(math.ceil(1_568 * 392 / 750) * 1.15)


def test_local_estimate_fails_for_unknown_image_model_and_malformed_schema() -> None:
    """Fail closed on missing model limits and schemas for the token-budget requirement."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    image: list[BaseMessage] = [
        HumanMessage(content=[{"type": "image_url", "image_url": "https://image.invalid/frame"}])
    ]
    with pytest.raises(EvaluationTokenCountError, match="No image token limits"):
        estimate_judge_input_tokens(image, model_name="vendor.unknown-model")
    with pytest.raises(EvaluationTokenCountError, match="could not be serialized"):
        estimate_judge_input_tokens(
            [HumanMessage(content="grade")],
            model_name="anthropic.claude-3-5-sonnet",
            tool_schemas={"unsupported": {1, 2}},
        )


def test_local_estimate_fails_for_malformed_image_block() -> None:
    """Reject malformed images for the evaluation-judge-token-budget requirement."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-estimate-judge-input-tokens)  # noqa: E501
    image: list[BaseMessage] = [HumanMessage(content=[{"type": "image"}])]

    with pytest.raises(EvaluationTokenCountError, match="no image source"):
        estimate_judge_input_tokens(image, model_name="anthropic.claude-3-5-sonnet")


def test_evaluation_settings_require_a_token_cap_and_explicit_rates() -> None:
    with pytest.raises(ValidationError):
        EvaluationSettings.model_validate(
            {
                "judge_model": "anthropic.claude-3-5-sonnet",
                "dataset": "role-tool-matrix",
                "aws_region": "us-east-1",
            }
        )


def test_evaluation_settings_accept_explicit_budget_and_pricing_config() -> None:
    settings = EvaluationSettings.model_validate(
        {
            "judge_model": "configured-model-id",
            "dataset": "role-tool-matrix",
            "AWS_REGION": "us-east-1",
            "SURESIGHT_EVAL_MAX_TOKENS_PER_RUN": 10_000,
            "SURESIGHT_EVAL_MAX_OUTPUT_TOKENS_PER_JUDGE": 512,
            "SURESIGHT_EVAL_INPUT_USD_PER_MILLION_TOKENS": 3.0,
            "SURESIGHT_EVAL_OUTPUT_USD_PER_MILLION_TOKENS": 15.0,
        }
    )

    assert settings.eval_max_tokens_per_run == 10_000
    assert settings.eval_max_output_tokens_per_judge == 512


def test_evaluation_settings_validate_the_output_reservation() -> None:
    with pytest.raises(ValidationError, match="below the run token cap"):
        EvaluationSettings.model_validate(
            {
                "judge_model": "anthropic.claude-3-5-sonnet",
                "dataset": "role-tool-matrix",
                "AWS_REGION": "us-east-1",
                "SURESIGHT_EVAL_MAX_TOKENS_PER_RUN": 100,
                "SURESIGHT_EVAL_MAX_OUTPUT_TOKENS_PER_JUDGE": 100,
                "SURESIGHT_EVAL_INPUT_USD_PER_MILLION_TOKENS": 1,
                "SURESIGHT_EVAL_OUTPUT_USD_PER_MILLION_TOKENS": 1,
            }
        )


def test_judge_without_count_tokens_support_uses_the_local_estimator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build an unsupported CountTokens judge using the local budget."""
    # Requirement link: [spec](../openspec/changes/household-event-notification-policy-and-eval-budget/specs/evaluation-judge-token-budget/spec.md#requirement-keep-local-budgeting-independent-of-bedrock-counttokens-support)  # noqa: E501
    settings = EvaluationSettings.model_validate(
        {
            "judge_model": "unsupported-provider-model",
            "dataset": "role-tool-matrix",
            "AWS_REGION": "us-east-1",
            "SURESIGHT_EVAL_MAX_TOKENS_PER_RUN": 100,
            "SURESIGHT_EVAL_MAX_OUTPUT_TOKENS_PER_JUDGE": 10,
            "SURESIGHT_EVAL_INPUT_USD_PER_MILLION_TOKENS": 1,
            "SURESIGHT_EVAL_OUTPUT_USD_PER_MILLION_TOKENS": 1,
        }
    )

    from unittest.mock import Mock

    model = Mock()

    def create_model(**_kwargs: Any) -> BaseChatModel:
        return cast(BaseChatModel, model)

    monkeypatch.setattr(
        "evals.langsmith_runner.ChatBedrockConverse",
        create_model,
    )
    configured_model, budget = build_capped_judge(settings)

    assert configured_model is model
    assert isinstance(budget, EvaluationTokenBudget)
