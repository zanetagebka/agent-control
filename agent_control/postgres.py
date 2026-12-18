"""Persistence for the API and worker, independent of the local Git controller."""

from collections.abc import Mapping
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event
from .postgres_runs import IdempotencyConflict as IdempotencyConflict
from .postgres_runs import PostgresRunStore


_MIGRATIONS = (
    (1, "0001_agents_and_runs.sql"),
    (2, "0002_run_queue.sql"),
    (3, "0003_events.sql"),
    (4, "0004_decisions.sql"),
    (5, "0005_latest_task_runs.sql"),
    (6, "0006_task_events.sql"),
)


class PermissionsVersionMismatch(Exception):
    """The settings changed since the caller last read them."""


class PostgresStore(PostgresRunStore):
    """Manage migrations and agents, with the existing run-store interface."""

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

    def register_agent(self, agent_id: str, adapter: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO agents (agent_id, adapter) VALUES (%s, %s)",
                (agent_id, adapter),
            )

    def get_agent(self, agent_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT * FROM agents WHERE agent_id = %s", (agent_id,)
            ).fetchone()

    def update_permissions(
        self, agent_id: str, expected_version: int, changes: Mapping[str, bool]
    ) -> int:
        if not changes or any(not key or type(value) is not bool for key, value in changes.items()):
            raise ValueError("Permission changes must contain named boolean toggles")
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                """
                UPDATE agents
                SET permissions = permissions || %s,
                    permissions_version = permissions_version + 1
                WHERE agent_id = %s AND permissions_version = %s
                RETURNING permissions_version
                """,
                (Jsonb(dict(changes)), agent_id, expected_version),
            ).fetchone()
            if row is not None:
                append_event(connection, "permissions.changed", {"permissions_version": row[0]}, agent_id=agent_id)
                return row[0]
            if connection.execute(
                "SELECT 1 FROM agents WHERE agent_id = %s", (agent_id,)
            ).fetchone() is None:
                raise KeyError(agent_id)
            raise PermissionsVersionMismatch(agent_id)
