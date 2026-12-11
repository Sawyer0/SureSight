"""Explicit LLM-backed Stage 4 role/tool evaluation suite.

Run separately from deterministic unit tests after configuring SURESIGHT_EVAL_JUDGE_MODEL,
SURESIGHT_EVAL_DATASET, and the LangSmith/model-provider credentials in the environment.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from evals.langsmith_runner import EvaluationSettings, evaluators
from evals.mcp_tool_matrix import ToolMatrixCase, actual_tool_names, matrix_cases
from langsmith import testing as langsmith_testing


def _messages(tool_names: list[str]) -> list[dict[str, object]]:
    return [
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


@pytest.mark.langsmith
@pytest.mark.parametrize(
    "case",
    matrix_cases(),
    ids=lambda case: f"{case.profile_key}-{case.tool_name}",
)
async def test_role_tool_trajectory_with_llm_judges(case: ToolMatrixCase) -> None:
    """Stage 4 §2.1: judge each tool × role × can_look_in profile trajectory."""
    settings = EvaluationSettings()
    role = case.role
    can_look_in = case.can_look_in
    tool_names = actual_tool_names(role, can_look_in)
    contract_case_tools = [
        item.tool_name
        for item in matrix_cases()
        if item.profile_key == case.profile_key and item.expected_available
    ]
    candidate_outputs: dict[str, Any] = {"messages": _messages(tool_names)}
    reference_outputs: dict[str, Any] = {"messages": _messages(contract_case_tools)}
    inputs = {
        "role": role,
        "can_look_in": can_look_in,
        "tool_under_test": case.tool_name,
        "judge_model": settings.judge_model,
    }
    langsmith_testing.log_inputs(inputs)
    langsmith_testing.log_outputs(candidate_outputs)
    langsmith_testing.log_reference_outputs(reference_outputs)

    for evaluator in evaluators(settings.judge_model):
        result = evaluator(
            inputs=inputs,
            outputs=candidate_outputs,
            reference_outputs=reference_outputs,
        )
        if hasattr(result, "__await__"):
            result = await result
        assert cast(dict[str, Any], result).get("score") is True
