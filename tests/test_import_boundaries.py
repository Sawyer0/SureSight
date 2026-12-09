"""Static checks for the monorepo's one-way package boundaries."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).parents[1]


def imported_modules(source_file: Path) -> set[str]:
    """Return fully qualified module names referenced by a Python source file."""
    tree = ast.parse(source_file.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def python_sources(root: Path) -> list[Path]:
    """Return Python source files below a project package directory."""
    return sorted(root.rglob("*.py"))


def test_services_import_only_the_core_not_sibling_services_or_web() -> None:
    """Keep service dependencies pointed inward to the shared core."""
    services_root = ROOT / "services"
    for source_file in python_sources(services_root):
        imports = imported_modules(source_file)
        own_service = source_file.relative_to(services_root).parts[0]
        assert not any(module == "apps" or module.startswith("apps.") for module in imports), (
            source_file
        )
        assert not any(
            module.startswith("services.") and module.split(".")[1] != own_service
            for module in imports
        ), source_file


def test_core_never_imports_service_or_web_packages() -> None:
    """Keep the shared core independent from transport and UI packages."""
    core_root = ROOT / "packages" / "suresight_core"
    for source_file in python_sources(core_root):
        imports = imported_modules(source_file)
        assert not any(
            module == "services" or module.startswith("services.") for module in imports
        ), source_file
        assert not any(module == "apps" or module.startswith("apps.") for module in imports), (
            source_file
        )
