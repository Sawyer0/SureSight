"""Tests for the SQL time-function lint OpenSpec requirement."""

from pathlib import Path

from scripts.check_sql_clock import violations


def test_sql_clock_lint_rejects_time_functions_and_allows_exceptions(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        '"""CURRENT_TIMESTAMP in documentation is allowed."""\n'
        'created = sa.Column(server_default=sa.text("CURRENT_TIMESTAMP"))\n'
        'query = "SELECT clock_timestamp()"\n',
        encoding="utf-8",
    )
    (tmp_path / "alembic" / "versions").mkdir(parents=True)
    (tmp_path / "alembic" / "versions" / "revision.py").write_text(
        'query = "SELECT now()"\n', encoding="utf-8"
    )
    (tmp_path / "queries.sql").write_text(
        "-- CURRENT_DATE in a comment is allowed\nSELECT CURRENT_DATE;\n", encoding="utf-8"
    )

    found = violations(tmp_path)

    assert len(found) == 2
    assert any("clock_timestamp" in item for item in found)
    assert any("CURRENT_DATE" in item for item in found)
