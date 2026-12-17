"""Persistence for the API and worker, independent of the local Git controller."""

from collections.abc import Mapping
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event


_MIGRATIONS = (
    (1, "0001_agents_and_runs.sql"),
    (2, "0002_run_queue.sql"),
    (3, "0003_events.sql"),
    (4, "0004_decisions.sql"),
)


class PermissionsVersionMismatch(Exception):
    """The settings changed since the caller last read them."""


class IdempotencyConflict(Exception):
    """The same request key was already used with a different intent."""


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

    def enqueue_run(
        self,
        run_id: str,
        *,
        agent_id: str,
        project_id: str,
        task_id: str,
        host_id: str,
        instruction: str,
        request_scope: str,
        idempotency_key: str,
    ):
        """Store an instruction and its permission snapshot in one transaction.

        The API supplies a scope for the authenticated user, operation and resource.
        Identifiers allocated by the server can differ on a retry.
        """
        if not request_scope or not idempotency_key or not instruction.strip():
            raise ValueError("Request scope, idempotency key and instruction are required")
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            stored = connection.execute(
                """
                INSERT INTO runs (
                    run_id, project_id, task_id, host_id, agent_id,
                    permissions_version, permissions_snapshot, state,
                    instruction, request_scope, idempotency_key
                )
                SELECT %s, %s, %s, %s, agent_id, permissions_version, permissions,
                       'queued', %s, %s, %s
                FROM agents WHERE agent_id = %s FOR SHARE
                ON CONFLICT (request_scope, idempotency_key) DO NOTHING
                RETURNING *
                """,
                (run_id, project_id, task_id, host_id, instruction, request_scope, idempotency_key, agent_id),
            ).fetchone()
            if stored is not None:
                self._record_run_state(connection, stored)
                return stored

            # A separate statement can see the committed winner of a concurrent insert.
            existing = connection.execute(
                "SELECT * FROM runs WHERE request_scope = %s AND idempotency_key = %s",
                (request_scope, idempotency_key),
            ).fetchone()
            if existing is None:
                raise KeyError(agent_id)
            if (existing["agent_id"], existing["project_id"], existing["instruction"]) != (
                agent_id, project_id, instruction
            ):
                raise IdempotencyConflict(idempotency_key)
            return existing

    def claim_next_run(self, host_id: str, worker_id: str):
        """Move one run on this host from queued to starting and record its owner."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            claimed = connection.execute(
                """
                WITH next_run AS (
                    SELECT run_id FROM runs
                    WHERE host_id = %s AND state = 'queued'
                    ORDER BY created_at, run_id
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE runs
                SET state = 'starting', claimed_by = %s, claimed_at = statement_timestamp()
                FROM next_run
                WHERE runs.run_id = next_run.run_id
                RETURNING runs.*
                """,
                (host_id, worker_id),
            ).fetchone()
            if claimed is not None:
                self._record_run_state(connection, claimed)
            return claimed

    @staticmethod
    def _record_run_state(connection, run) -> None:
        append_event(
            connection,
            "run.state_changed",
            {"state": run["state"]},
            project_id=run["project_id"],
            agent_id=run["agent_id"],
            task_id=run["task_id"],
            run_id=run["run_id"],
        )
