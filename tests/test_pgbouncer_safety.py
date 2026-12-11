"""OpenSpec: PgBouncer transaction-mode smoke verification rejects session SQL state."""

from __future__ import annotations

from pathlib import Path

from scripts.check_pgbouncer_safety import scan_violations, violations_in_sql


def test_runtime_sources_have_no_session_scoped_postgres_state() -> None:
    """Production query sources must remain safe on transaction-mode pooling."""
    assert scan_violations() == []


def test_session_state_is_rejected_but_transaction_state_is_allowed() -> None:
    assert violations_in_sql("SELECT pg_advisory_lock(7)") == ["session-scoped advisory lock"]
    assert violations_in_sql("LISTEN worker_events") == ["LISTEN session notification"]
    assert violations_in_sql("SET search_path = app") == [
        "session-scoped SET; use SET LOCAL or role configuration"
    ]
    assert violations_in_sql("SELECT 1;\nSET search_path = app") == [
        "session-scoped SET; use SET LOCAL or role configuration"
    ]
    assert violations_in_sql("SET LOCAL search_path = app") == []
    assert violations_in_sql("SELECT pg_advisory_xact_lock(7)") == []
    assert violations_in_sql("UPDATE app.homes SET name = 'LISTEN' WHERE id = %s") == []


def test_sql_time_state_in_comments_does_not_trigger_pooler_rule(tmp_path: Path) -> None:
    sql_file = tmp_path / "safe.sql"
    sql_file.write_text("-- SET search_path = app\nSELECT 1;", encoding="utf-8")

    assert violations_in_sql(sql_file.read_text(encoding="utf-8")) == []
