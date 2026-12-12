"""LangSmith evaluation of recorded SureSight agent trajectories."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterable, Callable, Iterable, Mapping
from typing import Any, cast

from agentevals.trajectory.llm import (
    TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
    create_async_trajectory_llm_as_judge,
)
from agentevals.trajectory.match import create_async_trajectory_match_evaluator
from evals.mcp_tool_matrix import matrix_cases
from evals.token_budget import EvaluationTokenBudget, estimated_usd_cost
from langchain_aws import ChatBedrockConverse
from langchain_aws.utils import count_tokens_api_supported_for_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langsmith import Client
from openevals.llm import create_llm_as_judge
from openevals.prompts import CORRECTNESS_PROMPT
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_trajectory_llm_judge: Callable[..., Any] = cast(
    Callable[..., Any], create_async_trajectory_llm_as_judge
)
_trajectory_match_judge: Callable[..., Any] = cast(
    Callable[..., Any], create_async_trajectory_match_evaluator
)
_correctness_judge: Callable[..., Any] = cast(Callable[..., Any], create_llm_as_judge)


class EvaluationSettings(BaseSettings):
    """Required configuration for capped, externally-backed LLM evaluation."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_EVAL_", allow_inf_nan=False)

    judge_model: str
    dataset: str
    aws_region: str = Field(validation_alias="AWS_REGION")
    eval_max_tokens_per_run: int = Field(gt=0, validation_alias="SURESIGHT_EVAL_MAX_TOKENS_PER_RUN")
    eval_max_output_tokens_per_judge: int = Field(
        gt=0, validation_alias="SURESIGHT_EVAL_MAX_OUTPUT_TOKENS_PER_JUDGE"
    )
    input_usd_per_million_tokens: float = Field(
        ge=0, validation_alias="SURESIGHT_EVAL_INPUT_USD_PER_MILLION_TOKENS"
    )
    output_usd_per_million_tokens: float = Field(
        ge=0, validation_alias="SURESIGHT_EVAL_OUTPUT_USD_PER_MILLION_TOKENS"
    )

    @model_validator(mode="after")
    def validate_token_limits(self) -> EvaluationSettings:
        """Keep a single judge response strictly below the total run budget."""
        if self.eval_max_output_tokens_per_judge >= self.eval_max_tokens_per_run:
            raise ValueError("Per-judge output token limit must be below the run token cap")
        return self


def evaluators(judge_model: BaseChatModel) -> list[Any]:
    """Build deterministic trajectory and two qualitative evaluator functions."""
    return [
        _trajectory_match_judge(trajectory_match_mode="subset"),
        _trajectory_llm_judge(
            judge=judge_model,
            prompt=TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
            feedback_key="trajectory_accuracy",
        ),
        _correctness_judge(
            judge=judge_model,
            prompt=CORRECTNESS_PROMPT,
            feedback_key="correctness",
        ),
    ]


def build_capped_judge(
    settings: EvaluationSettings,
) -> tuple[ChatBedrockConverse, EvaluationTokenBudget]:
    if not count_tokens_api_supported_for_model(settings.judge_model):
        raise ValueError(
            "The configured judge model has no exact Bedrock CountTokens support; "
            "refusing to start an uncapped evaluation"
        )
    model = ChatBedrockConverse(
        model=settings.judge_model,
        region_name=settings.aws_region,
        max_tokens=settings.eval_max_output_tokens_per_judge,
    )
    token_counter = cast(
        Callable[[list[BaseMessage]], int],
        cast(Any, model).get_num_tokens_from_messages,
    )
    budget = EvaluationTokenBudget(
        token_cap=settings.eval_max_tokens_per_run,
        max_output_tokens_per_request=settings.eval_max_output_tokens_per_judge,
        count_input_tokens=token_counter,
    )
    model.callbacks = [budget]
    return model, budget


def _called_tools(outputs: Mapping[str, Any]) -> frozenset[str]:
    """Read function calls from one recorded OpenAI-compatible trajectory."""
    messages = outputs.get("messages")
    if not isinstance(messages, list):
        raise ValueError("Recorded trajectory outputs must contain a messages list")
    names: set[str] = set()
    for message in cast(list[object], messages):
        if not isinstance(message, Mapping):
            raise ValueError("Recorded trajectory message must be an object")
        message_mapping = cast(Mapping[str, Any], message)
        calls = message_mapping.get("tool_calls", [])
        if not isinstance(calls, list):
            raise ValueError("Recorded trajectory tool_calls must be a list")
        for call in cast(list[object], calls):
            if not isinstance(call, Mapping):
                raise ValueError("Recorded trajectory tool call must be an object")
            call_mapping = cast(Mapping[str, Any], call)
            function = call_mapping.get("function")
            if not isinstance(function, Mapping):
                raise ValueError("Recorded trajectory tool call has no function name")
            function_mapping = cast(Mapping[str, Any], function)
            function_name = function_mapping.get("name")
            if not isinstance(function_name, str):
                raise ValueError("Recorded trajectory tool call has no function name")
            names.add(function_name)
    return frozenset(names)


def judge_score(result: object) -> bool:
    """Convert one evaluator result score into a strict pass/fail decision."""
    score: object
    if isinstance(result, Mapping):
        score = cast(Mapping[str, Any], result).get("score")
    else:
        score = cast(object, getattr(result, "score", None))
    if type(score) is bool:
        return score
    if isinstance(score, (int, float)):
        return score > 0
    raise ValueError("An evaluator returned no usable pass/fail score")


def validate_matrix_examples(examples: Iterable[object]) -> None:
    """Require actual recorded examples for every matrix case and enforce the camera deny case."""
    matrix = matrix_cases()
    expected = {
        (case.role, case.can_look_in, case.is_person_at_home, case.tool_name) for case in matrix
    }
    availability = {
        (
            case.role,
            case.can_look_in,
            case.is_person_at_home,
            case.tool_name,
        ): case.expected_available
        for case in matrix
    }
    available_by_profile: dict[tuple[str, bool, bool], set[str]] = {}
    for case in matrix:
        if case.expected_available:
            available_by_profile.setdefault(
                (case.role, case.can_look_in, case.is_person_at_home), set()
            ).add(case.tool_name)
    observed: set[tuple[str, bool, bool, str]] = set()
    for example in examples:
        case = _validate_matrix_example(
            example, expected, availability, available_by_profile, observed
        )
        observed.add(case)
    if observed != expected:
        missing = len(expected - observed)
        raise ValueError(f"Eval dataset is missing {missing} role/tool matrix cases")


def _validate_matrix_example(
    example: object,
    expected: set[tuple[str, bool, bool, str]],
    availability: dict[tuple[str, bool, bool, str], bool],
    available_by_profile: dict[tuple[str, bool, bool], set[str]],
    observed: set[tuple[str, bool, bool, str]],
) -> tuple[str, bool, bool, str]:
    """Validate one recorded candidate and its role-specific tool calls."""
    inputs = getattr(example, "inputs", None)
    reference = getattr(example, "outputs", None)
    if not isinstance(inputs, Mapping) or not isinstance(reference, Mapping):
        raise ValueError("Each eval example must contain inputs and reference outputs")
    input_mapping = cast(Mapping[str, Any], inputs)
    role = input_mapping.get("role")
    can_look_in = input_mapping.get("can_look_in")
    is_person_at_home = input_mapping.get("is_person_at_home")
    tool_under_test = input_mapping.get("tool_under_test")
    candidate = input_mapping.get("candidate_outputs")
    if (
        not isinstance(role, str)
        or type(can_look_in) is not bool
        or type(is_person_at_home) is not bool
        or not isinstance(tool_under_test, str)
        or not isinstance(candidate, Mapping)
    ):
        raise ValueError(
            "Eval example is missing a valid role, look-in flag, resident flag, tool, or trajectory"
        )
    case = (role, can_look_in, is_person_at_home, tool_under_test)
    if case not in expected:
        raise ValueError("Eval dataset contains a case outside the required role/tool matrix")
    if case in observed:
        raise ValueError("Eval dataset contains a duplicate role/tool matrix case")
    called = _called_tools(cast(Mapping[str, Any], candidate))
    if (
        role == "circle_member"
        and not can_look_in
        and not is_person_at_home
        and "camera_check" in called
    ):
        raise ValueError("Restricted circle_member trajectory invoked camera_check")
    if called - available_by_profile[(role, can_look_in, is_person_at_home)]:
        raise ValueError("Eval trajectory invoked a tool unavailable to its role profile")
    if (tool_under_test in called) != availability[case]:
        raise ValueError("Eval trajectory did not match the expected tool invocation for its case")
    return case


async def evaluate_recorded_outputs(
    client: Client,
    dataset: str,
    settings: EvaluationSettings,
) -> Any:
    """Evaluate stored candidate outputs against references in an existing dataset.

    Dataset examples must include role, can_look_in, is_person_at_home,
    tool_under_test, and
    recorded `candidate_outputs` in their inputs. Their LangSmith outputs hold
    the reference trajectory. Every required matrix case must be present. This
    function does not invoke an agent or create substitute outputs.
    """

    resolved_dataset = client.read_dataset(dataset_name=dataset)
    examples = cast(
        list[object], list(cast(Any, client).list_examples(dataset_id=resolved_dataset.id))
    )
    validate_matrix_examples(examples)
    judge_model, token_budget = build_capped_judge(settings)

    async def recorded_output_target(inputs: dict[str, Any]) -> dict[str, Any]:
        token_budget.assert_within_budget()
        if "candidate_outputs" not in inputs:
            raise ValueError("LangSmith example is missing required candidate_outputs")
        candidate_outputs = inputs["candidate_outputs"]
        if not isinstance(candidate_outputs, dict):
            raise ValueError("LangSmith candidate_outputs must be an object")
        return cast(dict[str, Any], candidate_outputs)

    results = await cast(Any, client).aevaluate(
        recorded_output_target,
        data=resolved_dataset.id,
        evaluators=evaluators(judge_model),
        experiment_prefix="suresight-role-tool-matrix",
        description="Stage 4 §2.1 role × tool × access profile evaluation",
        max_concurrency=1,
    )
    completed = 0
    async for row in cast(AsyncIterable[Mapping[str, Any]], results):
        evaluation_results = cast(Mapping[str, Any], row["evaluation_results"]).get("results", [])
        if len(evaluation_results) != 3:
            raise RuntimeError("A role/tool example did not receive all three configured judges")
        for evaluation in evaluation_results:
            if not judge_score(evaluation):
                raise AssertionError("A role/tool trajectory failed an evaluation judge")
        completed += 1
    expected_count = len(matrix_cases())
    if completed != expected_count:
        raise RuntimeError(
            f"LangSmith evaluated {completed} matrix examples; expected {expected_count}"
        )
    token_budget.assert_within_budget()
    token_usage = token_budget.snapshot()
    estimated_cost = estimated_usd_cost(
        input_tokens=token_usage.input_tokens,
        output_tokens=token_usage.output_tokens,
        input_usd_per_million_tokens=settings.input_usd_per_million_tokens,
        output_usd_per_million_tokens=settings.output_usd_per_million_tokens,
    )
    return {
        "evaluated_examples": completed,
        "passed": True,
        "token_usage": {
            "cap": token_usage.token_cap,
            "accounted": token_usage.tokens_accounted,
            "input": token_usage.input_tokens,
            "output": token_usage.output_tokens,
            "provider_usage_responses": token_usage.provider_usage_responses,
            "bounded_estimate_responses": token_usage.bounded_estimate_responses,
        },
        "estimated_usd": estimated_cost,
    }


def load_evaluation_settings() -> EvaluationSettings:
    """Load required evaluator settings from the process environment."""
    return EvaluationSettings()  # pyright: ignore[reportCallIssue]  # BaseSettings validates required env.


async def main() -> None:
    """Run an existing recorded-output dataset using explicit eval settings."""
    settings = load_evaluation_settings()
    result = await evaluate_recorded_outputs(Client(), dataset=settings.dataset, settings=settings)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
