"""Apply database migrations and provide the combined persistence interface."""

from importlib.resources import files

import psycopg

from .postgres_agents import PermissionsVersionMismatch as PermissionsVersionMismatch
from .postgres_agents import PostgresAgentStore
from .postgres_runs import IdempotencyConflict as IdempotencyConflict
from .postgres_runs import PostgresRunStore


_MIGRATIONS = (
    (1, "0001_agents_and_runs.sql"),
    (2, "0002_run_queue.sql"),
    (3, "0003_events.sql"),
    (4, "0004_decisions.sql"),
    (5, "0005_latest_task_runs.sql"),
    (6, "0006_task_events.sql"),
    (7, "0007_permission_requests.sql"),
    (8, "0008_default_codex_agent.sql"),
    (9, "0009_interrupted_runs.sql"),
    (10, "0010_run_herdr_terminal.sql"),
    (11, "0011_run_attachments.sql"),
    (12, "0012_agent_reply_lookup.sql"),
    (13, "0013_task_attachments.sql"),
    (14, "0014_project_sessions.sql"),
    (15, "0015_session_attention.sql"),
    (16, "0016_session_previews.sql"),
    (17, "0017_decision_kind.sql"),
    (18, "0018_session_lifecycle.sql"),
)


class PostgresStore(PostgresRunStore, PostgresAgentStore):
    """Manage migrations and preserve the existing run and agent interfaces."""

    def migrate(self) -> None:
        with psycopg.connect(self.dsn) as connection:
            # Serialize version checks and DDL across concurrent startup processes.
            connection.execute("SELECT pg_advisory_xact_lock(1095189297)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS agc_schema_migrations (
                    version integer PRIMARY KEY
                )
            """)
            applied = {row[0] for row in connection.execute("SELECT version FROM agc_schema_migrations")}
            for version, filename in _MIGRATIONS:
                if version not in applied:
                    migration = files("agent_control").joinpath("migrations", filename)
                    connection.execute(migration.read_text(encoding="utf-8"))
                    connection.execute("INSERT INTO agc_schema_migrations VALUES (%s)", (version,))
