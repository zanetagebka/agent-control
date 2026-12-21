"""Store and query run snapshots, queue entries, and worker claims."""

from contextlib import contextmanager
from hashlib import sha256

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event


class IdempotencyConflict(Exception):
    """The same request key was already used with a different intent."""

LIVE_RUN_STATES = ("starting", "active", "waiting_for_decision", "stop_requested")


class PostgresRunStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @contextmanager
    def worker_host_lock(self, host_id: str):
        """Exclusively own a host queue until this database session ends."""
        key = int.from_bytes(sha256(f"agent-control:worker:{host_id}".encode()).digest()[:8], "big", signed=True)
        with psycopg.connect(self.dsn) as connection:
            acquired = connection.execute("SELECT pg_try_advisory_lock(%s::bigint)", (key,)).fetchone()[0]
            connection.commit()
            if not acquired:
                raise RuntimeError("A worker already owns this host queue.")
            yield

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

    def find_request(self, scope: str, key: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT * FROM runs WHERE request_scope = %s AND idempotency_key = %s", (scope, key),
            ).fetchone()

    def has_pending_task_run(self, project_id: str, task_id: str) -> bool:
        with psycopg.connect(self.dsn) as connection:
            return connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM runs WHERE project_id = %s AND task_id = %s AND state = ANY(%s)
                )
                """,
                (project_id, task_id, ["queued", *LIVE_RUN_STATES]),
            ).fetchone()[0]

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
        attachments: dict[str, bytes] | None = None,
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
                for name, content in (attachments or {}).items():
                    connection.execute(
                        "INSERT INTO run_attachments (run_id, file_name, content) VALUES (%s, %s, %s)",
                        (run_id, name, content),
                    )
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
            if attachments is not None:
                stored_files = connection.execute(
                    "SELECT file_name, content FROM run_attachments WHERE run_id = %s",
                    (existing["run_id"],),
                )
                if {row["file_name"]: row["content"] for row in stored_files} != attachments:
                    raise IdempotencyConflict(idempotency_key)
            return existing

    def run_attachments(self, run_id: str) -> dict[str, bytes]:
        with psycopg.connect(self.dsn) as connection:
            return dict(connection.execute(
                "SELECT file_name, content FROM run_attachments WHERE run_id = %s ORDER BY file_name", (run_id,)
            ))

    @staticmethod
    def _pending_task_runs(connection, project_id: str, task_id: str):
        return connection.execute(
            """
            SELECT run_id, state FROM runs
            WHERE project_id = %s AND task_id = %s AND state = ANY(%s)
            ORDER BY run_id FOR UPDATE
            """,
            (project_id, task_id, ["queued", *LIVE_RUN_STATES]),
        ).fetchall()

    def request_task_setup_stop(self, project_id: str, task_id: str) -> None:
        """Ask the current worker to release the sandbox during setup."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            pending = self._pending_task_runs(connection, project_id, task_id)
            if any(run["state"] in {"active", "waiting_for_decision"} for run in pending):
                raise RuntimeError("Wait for the current run to finish before closing or deleting this task.")
            for run in pending:
                if run["state"] == "starting":
                    self._change_setup_state(connection, run["run_id"], "starting", "stop_requested")

    def setup_stop_requested(self, run_id: str, worker_id: str) -> bool:
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                "SELECT state FROM runs WHERE run_id = %s AND claimed_by = %s", (run_id, worker_id),
            ).fetchone()
            return row is not None and row[0] in {"stop_requested", "stopped"}

    def finish_setup_stop(self, run_id: str) -> None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            self._change_setup_state(connection, run_id, "stop_requested", "stopped")

    def _change_setup_state(self, connection, run_id: str, previous: str, state: str) -> None:
        run = connection.execute(
            "UPDATE runs SET state = %s WHERE run_id = %s AND state = %s RETURNING *",
            (state, run_id, previous),
        ).fetchone()
        if run is not None:
            self._record_run_state(connection, run)

    @contextmanager
    def cancel_pending_task_runs(self, project_id: str, task_id: str):
        """Stop unstarted runs while holding their row locks during task archival."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            pending = self._pending_task_runs(connection, project_id, task_id)
            if any(run["state"] not in {"queued", "stop_requested"} for run in pending):
                raise RuntimeError("Wait for the current run to finish before closing or deleting this task.")
            if pending:
                stopped = connection.execute(
                    "UPDATE runs SET state = 'stopped' WHERE run_id = ANY(%s) RETURNING *",
                    ([run["run_id"] for run in pending],),
                )
                for run in stopped:
                    self._record_run_state(connection, run)
            yield

    def claim_next_run(self, host_id: str, worker_id: str, *, project_ids: list[str] | None = None):
        """Move one run on this host from queued to starting and record its owner."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            claimed = connection.execute(
                """
                WITH next_run AS (
                    SELECT run_id FROM runs
                    WHERE host_id = %s AND state = 'queued'
                      AND (%s::text[] IS NULL OR project_id = ANY(%s::text[]))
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
                (host_id, project_ids, project_ids, worker_id),
            ).fetchone()
            if claimed is not None:
                self._record_run_state(connection, claimed)
            return claimed

    def defer_claimed_run(self, run_id: str, worker_id: str) -> None:
        """Release a claim that could not begin due to a pending project sign-in."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            run = connection.execute(
                """
                UPDATE runs
                SET state = 'queued', claimed_by = NULL, claimed_at = NULL
                WHERE run_id = %s AND state = 'starting' AND claimed_by = %s
                RETURNING *
                """,
                (run_id, worker_id),
            ).fetchone()
            if run is not None:
                self._record_run_state(connection, run)

    def set_claimed_run_state(self, run_id: str, worker_id: str, state: str, *, reply: str = "") -> None:
        previous = {
            "active": ["starting", "waiting_for_decision"],
            "finished": ["active"],
            "failed": ["starting", "active"],
            "outcome_unknown": ["active", "waiting_for_decision"],
        }[state]
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            updated = connection.execute(
                """
                UPDATE runs SET state = %s
                WHERE run_id = %s AND claimed_by = %s AND state = ANY(%s)
                RETURNING *
                """,
                (state, run_id, worker_id, previous),
            ).fetchone()
            if updated is None:
                raise RuntimeError("The worker no longer owns this run in the expected state.")
            if state == "outcome_unknown":
                connection.execute(
                    "UPDATE decisions SET state = 'stale' WHERE run_id = %s AND state = 'open'", (run_id,),
                )
            if state == "finished" and reply:
                append_event(
                    connection, "agent.message", {"text": reply},
                    project_id=updated["project_id"], agent_id=updated["agent_id"],
                    task_id=updated["task_id"], run_id=run_id,
                )
            self._record_run_state(connection, updated)

    def recover_interrupted_runs(self, host_id: str) -> int:
        """Mark abandoned claims after acquiring the host queue lock."""
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            interrupted = connection.execute(
                """
                UPDATE runs
                SET state = CASE WHEN state = 'stop_requested' THEN 'stopped' ELSE 'outcome_unknown' END
                WHERE host_id = %s AND state IN ('starting', 'active', 'waiting_for_decision', 'stop_requested')
                RETURNING *
                """,
                (host_id,),
            ).fetchall()
            for run in interrupted:
                connection.execute(
                    "UPDATE decisions SET state = 'stale' WHERE run_id = %s AND state = 'open'", (run["run_id"],),
                )
                self._record_run_state(connection, run)
            return len(interrupted)

    def bind_herdr_terminal(self, run_id: str, worker_id: str, address: str, created_ms: int) -> None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            run = connection.execute(
                """
                UPDATE runs SET herdr_terminal = %s, herdr_created_ms = %s
                WHERE run_id = %s AND claimed_by = %s AND state = 'active' AND herdr_terminal IS NULL
                RETURNING *
                """,
                (address, created_ms, run_id, worker_id),
            ).fetchone()
            if run is None:
                raise RuntimeError("Cannot bind a Herdr terminal to this run.")
            append_event(
                connection, "run.herdr_terminal_bound", {"address": address, "created_ms": created_ms},
                project_id=run["project_id"], agent_id=run["agent_id"], task_id=run["task_id"], run_id=run_id,
            )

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
