"""Persist and replay events in commit order."""

from collections.abc import Mapping

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def append_event(
    connection: psycopg.Connection,
    event_type: str,
    data: Mapping[str, object],
    *,
    agent_id: str,
    project_id: str | None = None,
    task_id: str | None = None,
    run_id: str | None = None,
) -> int:
    """Append within the transaction that changes the recorded state."""
    # Holding the counter row until commit prevents a higher ID becoming
    # visible while an earlier event is still uncommitted.
    with connection.cursor(row_factory=dict_row) as cursor:
        event = cursor.execute(
            """
            WITH next_event AS (
                UPDATE event_cursor
                SET last_event_id = last_event_id + 1
                WHERE singleton
                RETURNING last_event_id
            )
            INSERT INTO events (event_id, type, project_id, agent_id, task_id, run_id, data)
            SELECT last_event_id, %s, %s, %s, %s, %s, %s
            FROM next_event
            RETURNING event_id
            """,
            (event_type, project_id, agent_id, task_id, run_id, Jsonb(dict(data))),
        ).fetchone()
        if event is None:
            raise RuntimeError("Event cursor has not been initialized")
        return event["event_id"]


class PostgresEventStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def last_agent_reply(self, run_id: str) -> str | None:
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                """
                SELECT data->>'text' FROM events
                WHERE run_id = %s AND type = 'agent.message'
                ORDER BY event_id DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()
            return row[0] if row else None

    def read_after(
        self,
        event_id: int,
        *,
        project_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ):
        """Return a page for a scope already authorized by the caller."""
        if project_id is None and agent_id is None:
            raise ValueError("A project or agent scope is required")
        if task_id is not None and project_id is None:
            raise ValueError("A task scope requires a project")
        if event_id < 0 or limit < 1:
            raise ValueError("Event ID must be nonnegative and limit must be positive")
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                """
                SELECT event_id, type, created_at, project_id, agent_id, task_id, run_id, data
                FROM events
                WHERE event_id > %s
                  AND (%s::text IS NULL OR project_id = %s)
                  AND (%s::text IS NULL OR agent_id = %s)
                  AND (%s::text IS NULL OR task_id = %s)
                ORDER BY event_id
                LIMIT %s
                """,
                (event_id, project_id, project_id, agent_id, agent_id, task_id, task_id, limit),
            ).fetchall()
