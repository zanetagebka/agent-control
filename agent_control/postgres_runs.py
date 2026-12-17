"""Store and query run snapshots, queue entries, and worker claims."""

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event


class IdempotencyConflict(Exception):
    """The same request key was already used with a different intent."""


class PostgresRunStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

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

    def latest_task_runs(self, project_id: str, task_ids: list[str]) -> dict[str, str]:
        """Resolve the most recent managed run for each requested task."""
        if not task_ids:
            return {}
        with psycopg.connect(self.dsn) as connection:
            rows = connection.execute(
                """
                SELECT tasks.task_id, latest.run_id
                FROM unnest(%s::text[]) AS tasks(task_id)
                CROSS JOIN LATERAL (
                    SELECT run_id FROM runs
                    WHERE project_id = %s AND task_id = tasks.task_id AND state IS NOT NULL
                    ORDER BY created_at DESC, run_id DESC
                    LIMIT 1
                ) AS latest
                """,
                (task_ids, project_id),
            )
            return dict(rows)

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
