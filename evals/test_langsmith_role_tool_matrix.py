"""Explicit LLM-backed Stage 4 role/tool evaluation suite."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from evals.langsmith_runner import (
    evaluate_recorded_outputs,
    judge_score,
    load_evaluation_settings,
    validate_matrix_examples,
)
from evals.mcp_tool_matrix import matrix_cases
from langsmith import Client


@dataclass(frozen=True)
class RecordedExample:
    """The subset of a LangSmith Example consumed by matrix validation."""

    inputs: dict[str, Any]
    outputs: dict[str, Any]


def _trajectory(tool_names: tuple[str, ...]) -> dict[str, Any]:
    return {
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": "{}"},
                    }
                    for index, name in enumerate(tool_names)
                ],
            }
        ]
    }


def _recorded_matrix_examples() -> list[RecordedExample]:
    """Create validator-only examples with the required shape for all matrix cases."""
    examples: list[RecordedExample] = []
    for case in matrix_cases():
        calls = (case.tool_name,) if case.expected_available else ()
        trajectory = _trajectory(calls)
        examples.append(
            RecordedExample(
                inputs={
                    "role": case.role,
                    "can_look_in": case.can_look_in,
                    "is_person_at_home": case.is_person_at_home,
                    "tool_under_test": case.tool_name,
                    "candidate_outputs": trajectory,
                },
                outputs=trajectory,
            )
        )
    return examples


def test_recorded_examples_cover_all_role_tool_cases() -> None:
    """Stage 4 §2.1: dataset validation requires every role and access profile."""
    validate_matrix_examples(_recorded_matrix_examples())


def test_recorded_examples_must_cover_every_matrix_case() -> None:
    """An incomplete external dataset fails before running LLM judges."""
    with pytest.raises(ValueError, match="missing 1"):
        validate_matrix_examples(_recorded_matrix_examples()[:-1])


@pytest.mark.parametrize(("score", "expected"), [(True, True), (1, True), (0, False)])
def test_judge_score_is_a_strict_pass_fail_value(score: object, expected: bool) -> None:
    """Evaluation judge results are converted into an enforcing CI decision."""
    assert judge_score({"score": score}) is expected


def test_restricted_circle_member_trajectory_cannot_call_camera_check() -> None:
    """Stage 4 §2.1: circle_member without look-in access never invokes camera_check."""
    examples = _recorded_matrix_examples()
    restricted_camera_case = next(
        index
        for index, example in enumerate(examples)
        if example.inputs["role"] == "circle_member"
        and example.inputs["can_look_in"] is False
        and example.inputs["is_person_at_home"] is False
        and example.inputs["tool_under_test"] == "camera_check"
    )
    malicious_calls = _trajectory(("camera_check",))
    original = examples[restricted_camera_case]
    examples[restricted_camera_case] = RecordedExample(
        inputs={**original.inputs, "candidate_outputs": malicious_calls},
        outputs=original.outputs,
    )

    with pytest.raises(ValueError, match="invoked camera_check"):
        validate_matrix_examples(examples)


@pytest.mark.langsmith
@pytest.mark.asyncio
async def test_recorded_role_tool_matrix_with_llm_judges() -> None:
    """Run all recorded role/tool cases with trajectory and correctness judges."""
    settings = load_evaluation_settings()
    await evaluate_recorded_outputs(
        Client(),
        dataset=settings.dataset,
        settings=settings,
    )
