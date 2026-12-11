"""LangSmith evaluation of recorded SureSight agent trajectories."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, Callable, Iterable, Mapping
from typing import Any, cast

from agentevals.trajectory.llm import (
    TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
    create_async_trajectory_llm_as_judge,
)
from agentevals.trajectory.match import create_async_trajectory_match_evaluator
from evals.mcp_tool_matrix import matrix_cases
from langsmith import Client
from openevals.llm import create_llm_as_judge
from openevals.prompts import CORRECTNESS_PROMPT
from pydantic_settings import BaseSettings, SettingsConfigDict

_trajectory_llm_judge: Callable[..., Any] = cast(
    Callable[..., Any], create_async_trajectory_llm_as_judge
)
_trajectory_match_judge: Callable[..., Any] = cast(
    Callable[..., Any], create_async_trajectory_match_evaluator
)
_correctness_judge: Callable[..., Any] = cast(Callable[..., Any], create_llm_as_judge)


class EvaluationSettings(BaseSettings):
    """Required configuration for explicit, externally-backed LLM evaluation."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_EVAL_")

    judge_model: str
    dataset: str


def evaluators(judge_model: str) -> list[Any]:
    """Build deterministic trajectory and two qualitative evaluator functions."""
    return [
        _trajectory_match_judge(trajectory_match_mode="subset"),
        _trajectory_llm_judge(
            model=judge_model,
            prompt=TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
            feedback_key="trajectory_accuracy",
        ),
        _correctness_judge(
            model=judge_model,
            prompt=CORRECTNESS_PROMPT,
            feedback_key="correctness",
        ),
    ]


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
    expected = {(case.role, case.can_look_in, case.tool_name) for case in matrix}
    availability = {
        (case.role, case.can_look_in, case.tool_name): case.expected_available for case in matrix
    }
    available_by_profile: dict[tuple[str, bool], set[str]] = {}
    for case in matrix:
        if case.expected_available:
            available_by_profile.setdefault((case.role, case.can_look_in), set()).add(
                case.tool_name
            )
    observed: set[tuple[str, bool, str]] = set()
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
    expected: set[tuple[str, bool, str]],
    availability: dict[tuple[str, bool, str], bool],
    available_by_profile: dict[tuple[str, bool], set[str]],
    observed: set[tuple[str, bool, str]],
) -> tuple[str, bool, str]:
    """Validate one recorded candidate and its role-specific tool calls."""
    inputs = getattr(example, "inputs", None)
    reference = getattr(example, "outputs", None)
    if not isinstance(inputs, Mapping) or not isinstance(reference, Mapping):
        raise ValueError("Each eval example must contain inputs and reference outputs")
    input_mapping = cast(Mapping[str, Any], inputs)
    role = input_mapping.get("role")
    can_look_in = input_mapping.get("can_look_in")
    tool_under_test = input_mapping.get("tool_under_test")
    candidate = input_mapping.get("candidate_outputs")
    if (
        not isinstance(role, str)
        or type(can_look_in) is not bool
        or not isinstance(tool_under_test, str)
        or not isinstance(candidate, Mapping)
    ):
        raise ValueError("Eval example is missing a valid role, look-in flag, tool, or trajectory")
    case = (role, can_look_in, tool_under_test)
    if case not in expected:
        raise ValueError("Eval dataset contains a case outside the required role/tool matrix")
    if case in observed:
        raise ValueError("Eval dataset contains a duplicate role/tool matrix case")
    called = _called_tools(cast(Mapping[str, Any], candidate))
    if role == "circle_member" and not can_look_in and "camera_check" in called:
        raise ValueError("Restricted circle_member trajectory invoked camera_check")
    if called - available_by_profile[(role, can_look_in)]:
        raise ValueError("Eval trajectory invoked a tool unavailable to its role profile")
    if (tool_under_test in called) != availability[case]:
        raise ValueError("Eval trajectory did not match the expected tool invocation for its case")
    return case


async def evaluate_recorded_outputs(
    client: Client,
    dataset: str,
    judge_model: str,
) -> Any:
    """Evaluate stored candidate outputs against references in an existing dataset.

    Dataset examples must include role, can_look_in, tool_under_test, and
    recorded `candidate_outputs` in their inputs. Their LangSmith outputs hold
    the reference trajectory. Every required matrix case must be present. This
    function does not invoke an agent or create substitute outputs.
    """

    resolved_dataset = client.read_dataset(dataset_name=dataset)
    examples = cast(
        list[object], list(cast(Any, client).list_examples(dataset_id=resolved_dataset.id))
    )
    validate_matrix_examples(examples)

    async def recorded_output_target(inputs: dict[str, Any]) -> dict[str, Any]:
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
        description="Stage 4 §2.1 role × tool × can_look_in evaluation",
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
    return {"evaluated_examples": completed, "passed": True}


def load_evaluation_settings() -> EvaluationSettings:
    """Load required evaluator settings from the process environment."""
    return EvaluationSettings()  # pyright: ignore[reportCallIssue]  # BaseSettings validates required env.


async def main() -> None:
    """Run an existing recorded-output dataset using explicit eval settings."""
    settings = load_evaluation_settings()
    await evaluate_recorded_outputs(
        Client(),
        dataset=settings.dataset,
        judge_model=settings.judge_model,
    )


if __name__ == "__main__":
    asyncio.run(main())
