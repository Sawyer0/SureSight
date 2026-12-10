"""Static checks for rules that don't need to remain as agent prose."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
PYTHON_ROOTS = (ROOT / "packages", ROOT / "services")
HOME_PATH_PATTERN = re.compile(r"/(?:home|Users)/[^/]+/")
SQL_TIME_FUNCTION_PATTERN = re.compile(
    r"(?<![\w.])(?:now\s*\(|(?:current_timestamp|transaction_timestamp|"
    r"statement_timestamp|clock_timestamp|localtime|current_date)\b)",
    re.IGNORECASE,
)
DISALLOWED_IDENTIFIERS = {
    "util",
    "utils",
    "helper",
    "helpers",
    "common",
    "shared",
    "misc",
    "manager",
    "handler",
    "handlers",
}
PUBLIC_CONTRACT_IDENTIFIERS = {"set_manager", "is_manager"}
FRAMEWORK_CALLBACK_FILE = Path("services/agent/middleware.py")


def python_sources() -> list[Path]:
    """Return Python source files in packages and services."""
    return sorted(
        path
        for source_root in PYTHON_ROOTS
        for path in source_root.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def is_framework_callback_name(
    node: ast.AST, source_file: Path, parents: dict[ast.AST, ast.AST]
) -> bool:
    """Recognize the `handler` parameter required by AgentMiddleware."""
    if source_file.relative_to(ROOT) != FRAMEWORK_CALLBACK_FILE:
        return False
    if isinstance(node, ast.arg):
        matches_name = node.arg == "handler"
    elif isinstance(node, ast.Name):
        matches_name = node.id == "handler"
    else:
        return False
    if not matches_name:
        return False
    enclosing = parents.get(node)
    while enclosing is not None:
        if isinstance(enclosing, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return enclosing.name == "awrap_tool_call"
        enclosing = parents.get(enclosing)
    return False


def test_python_identifiers_are_domain_specific() -> None:
    """Reject generic names while preserving established contract identifiers."""
    for source_file in python_sources():
        assert source_file.stem not in DISALLOWED_IDENTIFIERS, source_file
        tree = ast.parse(source_file.read_text(encoding="utf-8"))
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            identifier = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                identifier = node.name
            elif isinstance(node, ast.Name):
                identifier = node.id
            elif isinstance(node, ast.arg):
                identifier = node.arg
            if identifier is None or identifier in PUBLIC_CONTRACT_IDENTIFIERS:
                continue
            if is_framework_callback_name(node, source_file, parents):
                continue
            assert identifier not in DISALLOWED_IDENTIFIERS, (
                source_file,
                identifier,
            )


def test_environment_reads_stay_in_settings_modules() -> None:
    """Keep direct Python environment access in dedicated config modules."""
    for source_file in python_sources():
        tree = ast.parse(source_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            direct_environment_access = (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in {"environ", "getenv"}
            )
            if direct_environment_access:
                assert source_file.name == "settings.py", source_file


def test_source_has_no_machine_specific_home_paths() -> None:
    """Keep local machine paths out of production Python source."""
    for source_file in python_sources():
        source = source_file.read_text(encoding="utf-8")
        assert HOME_PATH_PATTERN.search(source) is None, source_file


def test_application_sql_binds_time_instead_of_using_sql_clock() -> None:
    """Enforce the SQL time-function lint requirement in OpenSpec.

    Requirement: openspec/changes/mcp-and-system-testing-architecture/specs/
    postgres-and-ring-test-harness/spec.md, "Explicit now parameter binding
    and SQL time-function lint".
    """
    prohibited_sql = (
        "now()",
        "CURRENT_TIMESTAMP",
        "transaction_timestamp()",
        "statement_timestamp()",
        "clock_timestamp()",
        "localtime",
        "current_date",
    )
    assert all(SQL_TIME_FUNCTION_PATTERN.search(value) for value in prohibited_sql)
    assert SQL_TIME_FUNCTION_PATTERN.search("datetime.now()") is None
    core_root = ROOT / "packages" / "suresight_core"
    for source_file in sorted(core_root.rglob("*.py")):
        if "alembic" in source_file.parts:
            continue
        tree = ast.parse(source_file.read_text(encoding="utf-8"))
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        docstrings = {
            ast.get_docstring(node)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if node.value in docstrings:
                continue
            parent = parents.get(node)
            allowed_server_default = False
            while parent is not None:
                if isinstance(parent, ast.keyword) and parent.arg == "server_default":
                    allowed_server_default = True
                    break
                parent = parents.get(parent)
            if allowed_server_default:
                continue
            assert SQL_TIME_FUNCTION_PATTERN.search(node.value) is None, (
                source_file,
                node.lineno,
                node.value,
            )
