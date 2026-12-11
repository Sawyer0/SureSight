"""Stage 4 §2.1 tool × role × can_look_in eval coverage."""

from __future__ import annotations

import pytest
from evals.mcp_tool_matrix import (
    ToolMatrixCase,
    actual_tool_names,
    matrix_cases,
)


@pytest.mark.parametrize(
    "case",
    matrix_cases(),
    ids=lambda case: f"{case.profile_key}-{case.tool_name}",
)
def test_tools_list_matches_role_look_in_contract(case: ToolMatrixCase) -> None:
    """Stage 4 §2.1: only tools in the locked role profile are advertised."""
    assert (case.tool_name in actual_tool_names(case.role, case.can_look_in)) is (
        case.expected_available
    )
