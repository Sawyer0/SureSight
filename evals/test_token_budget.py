"""Stage 4 §2.3 fail-closed staged LLM evaluation token accounting."""

from __future__ import annotations

from uuid import uuid4

import pytest
from evals.langsmith_runner import EvaluationSettings, build_capped_judge
from evals.token_budget import (
    EvaluationTokenBudget,
    EvaluationTokenCapExceeded,
    estimated_usd_cost,
)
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


def test_budget_reserves_before_call_and_reconciles_provider_usage() -> None:
    budget = EvaluationTokenBudget(
        token_cap=20,
        max_output_tokens_per_request=6,
        count_input_tokens=lambda messages: 4 * len(messages),
    )
    request_id = uuid4()
    budget.on_chat_model_start({}, [[HumanMessage(content="grade this")]], run_id=request_id)

    reserved = budget.snapshot()
    assert reserved.tokens_accounted == 10
    assert reserved.output_tokens_reserved == 6

    budget.on_llm_end(_usage_result(5, 3), run_id=request_id)
    result = budget.snapshot()
    assert result.tokens_accounted == 8
    assert result.input_tokens == 5
    assert result.output_tokens == 3
    assert result.provider_usage_responses == 1
    assert result.bounded_estimate_responses == 0
    budget.assert_within_budget()


def test_budget_blocks_before_inference_when_prompt_plus_output_would_exceed_cap() -> None:
    counter_calls = 0

    def count_prompt(_messages: list[BaseMessage]) -> int:
        nonlocal counter_calls
        counter_calls += 1
        return 3

    budget = EvaluationTokenBudget(
        token_cap=10,
        max_output_tokens_per_request=8,
        count_input_tokens=count_prompt,
    )
    with pytest.raises(EvaluationTokenCapExceeded, match="token cap"):
        budget.on_chat_model_start({}, [[HumanMessage(content="grade")]], run_id=uuid4())

    assert counter_calls == 1
    assert budget.snapshot().tokens_accounted == 0
    with pytest.raises(EvaluationTokenCapExceeded, match="stopped at its token cap"):
        budget.assert_within_budget()


def test_budget_uses_full_reservation_when_provider_usage_is_missing() -> None:
    budget = EvaluationTokenBudget(
        token_cap=20,
        max_output_tokens_per_request=5,
        count_input_tokens=lambda _messages: 4,
    )
    request_id = uuid4()
    budget.on_chat_model_start({}, [[HumanMessage(content="grade")]], run_id=request_id)
    budget.on_llm_end(LLMResult(generations=[[]]), run_id=request_id)

    snapshot = budget.snapshot()
    assert snapshot.tokens_accounted == 9
    assert snapshot.input_tokens == 4
    assert snapshot.output_tokens == 5
    assert snapshot.bounded_estimate_responses == 1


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


def test_uncountable_judge_model_fails_before_model_or_judge_creation() -> None:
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

    with pytest.raises(ValueError, match="exact Bedrock CountTokens support"):
        build_capped_judge(settings)
