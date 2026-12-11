"""LangSmith evaluation of recorded SureSight agent trajectories."""

from __future__ import annotations

import asyncio
from typing import Any, cast

from agentevals.trajectory.llm import (
    TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
    create_async_trajectory_llm_as_judge,
)
from agentevals.trajectory.match import create_async_trajectory_match_evaluator
from langsmith import Client
from openevals.llm import create_llm_as_judge
from openevals.prompts import CORRECTNESS_PROMPT
from pydantic_settings import BaseSettings, SettingsConfigDict


class EvaluationSettings(BaseSettings):
    """Required configuration for explicit, externally-backed LLM evaluation."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_EVAL_")

    judge_model: str
    dataset: str


def evaluators(judge_model: str) -> list[Any]:
    """Build deterministic trajectory and two qualitative evaluator functions."""
    return [
        create_async_trajectory_match_evaluator(trajectory_match_mode="subset"),
        create_async_trajectory_llm_as_judge(
            model=judge_model,
            prompt=TRAJECTORY_ACCURACY_PROMPT_WITH_REFERENCE,
            feedback_key="trajectory_accuracy",
        ),
        create_llm_as_judge(
            model=judge_model,
            prompt=CORRECTNESS_PROMPT,
            feedback_key="correctness",
        ),
    ]


async def evaluate_recorded_outputs(
    client: Client,
    dataset: str,
    judge_model: str,
) -> Any:
    """Evaluate stored candidate outputs against references in an existing dataset.

    Dataset examples must include `candidate_outputs` in their inputs and
    `reference_outputs` as their reference output. This function does not
    invoke an agent or create substitute outputs.
    """

    async def recorded_output_target(inputs: dict[str, Any]) -> dict[str, Any]:
        if "candidate_outputs" not in inputs:
            raise ValueError("LangSmith example is missing required candidate_outputs")
        candidate_outputs = inputs["candidate_outputs"]
        if not isinstance(candidate_outputs, dict):
            raise ValueError("LangSmith candidate_outputs must be an object")
        return cast(dict[str, Any], candidate_outputs)

    return await client.aevaluate(
        recorded_output_target,
        data=dataset,
        evaluators=evaluators(judge_model),
        experiment_prefix="suresight-role-tool-matrix",
        description="Stage 4 §2.1 role × tool × can_look_in evaluation",
    )


async def main() -> None:
    """Run an existing recorded-output dataset using explicit eval settings."""
    settings = EvaluationSettings()
    await evaluate_recorded_outputs(
        Client(),
        dataset=settings.dataset,
        judge_model=settings.judge_model,
    )


if __name__ == "__main__":
    asyncio.run(main())
