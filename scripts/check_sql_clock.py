"""Reject SQL clock functions in application source outside documented exceptions."""

from __future__ import annotations

import ast
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "suresight_core"
TIME_FUNCTION = re.compile(
    r"\b(?:now|transaction_timestamp|statement_timestamp|clock_timestamp)\s*\(\s*\)"
    r"|\b(?:current_timestamp|localtime|current_date)\b",
    re.IGNORECASE,
)


def _offsets(source: str) -> list[int]:
    starts = [0]
    for index, character in enumerate(source):
        if character == "\n":
            starts.append(index + 1)
    return starts


def _position(offsets: list[int], line: int, column: int) -> int:
    return offsets[line - 1] + column


def _ast_position(source: str, offsets: list[int], line: int, column: int) -> int:
    line_text = source.splitlines(keepends=True)[line - 1]
    character_column = len(line_text.encode("utf-8")[:column].decode("utf-8", errors="ignore"))
    return _position(offsets, line, character_column)


def _mask(source: str, start: int, end: int) -> str:
    return source[:start] + " " * (end - start) + source[end:]


def _excluded_spans(syntax_tree: ast.AST, source: str, offsets: list[int]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for node in ast.walk(syntax_tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            expression = body[0].value
            if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
                assert expression.end_lineno is not None
                assert expression.end_col_offset is not None
                spans.append(
                    (
                        _ast_position(source, offsets, expression.lineno, expression.col_offset),
                        _ast_position(
                            source, offsets, expression.end_lineno, expression.end_col_offset
                        ),
                    )
                )
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "server_default":
                    value = keyword.value
                    assert value.end_lineno is not None
                    assert value.end_col_offset is not None
                    spans.append(
                        (
                            _ast_position(source, offsets, value.lineno, value.col_offset),
                            _ast_position(source, offsets, value.end_lineno, value.end_col_offset),
                        )
                    )
    return spans


def _python_scan_source(path: Path, source: str) -> str:
    offsets = _offsets(source)
    masked = source
    try:
        syntax_tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        raise ValueError(f"cannot parse {path}: {error}") from error

    # Exclude docstrings and SQLAlchemy server_default values from scanning.
    for start, end in _excluded_spans(syntax_tree, source, offsets):
        masked = _mask(masked, start, end)

    # Inspect SQL string literals only; Python clock methods such as `.now()` are
    # unrelated to SQL's transaction-time functions.
    fragments: list[str] = []
    masked_offsets = _offsets(masked)
    for token in tokenize.generate_tokens(iter(masked.splitlines(keepends=True)).__next__):
        if token.type != tokenize.STRING:
            continue
        start = _position(masked_offsets, *token.start)
        end = _position(masked_offsets, *token.end)
        if masked[start:end].isspace():
            continue
        try:
            value = ast.literal_eval(token.string)
        except (SyntaxError, ValueError):
            continue
        if isinstance(value, str):
            fragments.append(value)
    return "\n".join(fragments)


def _sql_scan_source(source: str) -> str:
    # SQL files may contain line and block comments; neither is executable SQL.
    source = re.sub(r"--[^\n]*", lambda match: " " * len(match.group()), source)
    return re.sub(r"/\*.*?\*/", lambda match: " " * len(match.group()), source, flags=re.DOTALL)


def violations(root: Path = CORE) -> list[str]:
    failures: list[str] = []
    for path in sorted((*root.rglob("*.py"), *root.rglob("*.sql"))):
        relative = path.relative_to(root).as_posix()
        if relative.startswith("alembic/versions/"):
            continue
        source = path.read_text(encoding="utf-8")
        scan_source = (
            _python_scan_source(path, source) if path.suffix == ".py" else _sql_scan_source(source)
        )
        for match in TIME_FUNCTION.finditer(scan_source):
            line = scan_source.count("\n", 0, match.start()) + 1
            failures.append(f"{relative}:{line}: SQL time function {match.group()!r}")
    return failures


def main() -> int:
    failures = violations()
    if failures:
        print("SQL time-function lint failed:", file=sys.stderr)
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("SQL time-function lint passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
