"""Persistence for the API and worker, independent of the local Git controller."""

from collections.abc import Mapping

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


_MIGRATIONS = (
    (1, """
        CREATE TABLE agents (
            agent_id text PRIMARY KEY,
            adapter text NOT NULL,
            permissions_version bigint NOT NULL DEFAULT 1 CHECK (permissions_version > 0),
            permissions jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(permissions) = 'object')
        );

        CREATE TABLE runs (
            run_id text PRIMARY KEY,
            project_id text NOT NULL,
            task_id text NOT NULL,
            host_id text NOT NULL,
            agent_id text NOT NULL REFERENCES agents (agent_id),
            permissions_version bigint NOT NULL CHECK (permissions_version > 0),
            permissions_snapshot jsonb NOT NULL CHECK (jsonb_typeof(permissions_snapshot) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now()
        );
    """),
)


class PermissionsVersionMismatch(Exception):
    """The settings changed since the caller last read them."""


class PostgresStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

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
            for version, statements in _MIGRATIONS:
                if version not in applied:
                    connection.execute(statements)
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
                return row[0]
            if connection.execute(
                "SELECT 1 FROM agents WHERE agent_id = %s", (agent_id,)
            ).fetchone() is None:
                raise KeyError(agent_id)
            raise PermissionsVersionMismatch(agent_id)

    def create_run(self, run_id: str, *, agent_id: str, project_id: str, task_id: str, host_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                INSERT INTO runs (
                    run_id, project_id, task_id, host_id, agent_id,
                    permissions_version, permissions_snapshot
                )
                SELECT %s, %s, %s, %s, agent_id, permissions_version, permissions
                FROM agents WHERE agent_id = %s FOR SHARE
                RETURNING *
                """,
                (run_id, project_id, task_id, host_id, agent_id),
            ).fetchone()
            if row is None:
                raise KeyError(agent_id)
            return row

    def get_run(self, run_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT * FROM runs WHERE run_id = %s", (run_id,)
            ).fetchone()
