"""Store project sessions and read their turns from existing runs and events."""

import psycopg
from psycopg.rows import dict_row


_TURNS = """
    SELECT run.run_id, run.state, run.instruction, run.created_at, reply.text AS reply
    FROM runs AS run
    LEFT JOIN LATERAL (
        SELECT data->>'text' AS text FROM events
        WHERE run_id = run.run_id AND type = 'agent.message'
        ORDER BY event_id DESC LIMIT 1
    ) AS reply ON true
    WHERE run.project_id = %s AND run.task_id = %s AND run.state IS NOT NULL
"""


class PostgresConversationStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def create(self, session_id: str, project_id: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO project_sessions (session_id, project_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (session_id, project_id),
            )

    def get(self, session_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT * FROM project_sessions WHERE session_id = %s", (session_id,),
            ).fetchone()

    def list(self, project_ids: list[str], *, offset: int = 0, attention_only: bool = False):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                """
                SELECT sessions.*, latest.state, COALESCE(latest.created_at, sessions.created_at) AS updated_at
                FROM project_sessions AS sessions
                LEFT JOIN LATERAL (
                    SELECT run_id, state, created_at FROM runs
                    WHERE project_id = sessions.project_id AND task_id = sessions.task_id AND state IS NOT NULL
                    ORDER BY created_at DESC, run_id DESC LIMIT 1
                ) AS latest ON true
                WHERE sessions.project_id = ANY(%s)
                  AND (NOT %s OR (
                      sessions.last_seen_run_id IS DISTINCT FROM latest.run_id
                      AND (
                          latest.state IN ('failed', 'outcome_unknown')
                          OR (latest.state = 'finished' AND EXISTS (
                              SELECT 1 FROM events
                              WHERE run_id = latest.run_id AND type = 'agent.message'
                          ))
                      )
                  ))
                ORDER BY updated_at DESC, sessions.session_id DESC
                LIMIT 51 OFFSET %s
                """,
                (project_ids, attention_only, offset),
            ).fetchall()

    def count_attention(self, project_ids: list[str]) -> int:
        if not project_ids:
            return 0
        with psycopg.connect(self.dsn) as connection:
            return connection.execute(
                """
                SELECT count(*) FROM project_sessions AS sessions
                JOIN LATERAL (
                    SELECT run_id, state FROM runs
                    WHERE project_id = sessions.project_id AND task_id = sessions.task_id AND state IS NOT NULL
                    ORDER BY created_at DESC, run_id DESC LIMIT 1
                ) AS latest ON true
                WHERE sessions.project_id = ANY(%s)
                  AND sessions.last_seen_run_id IS DISTINCT FROM latest.run_id
                  AND (latest.state IN ('failed', 'outcome_unknown') OR
                       (latest.state = 'finished' AND EXISTS (
                           SELECT 1 FROM events WHERE run_id = latest.run_id AND type = 'agent.message'
                       )))
                """,
                (project_ids,),
            ).fetchone()[0]

    def mark_seen(self, session_id: str, run_id: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                UPDATE project_sessions AS sessions SET last_seen_run_id = %s
                WHERE sessions.session_id = %s AND sessions.last_seen_run_id IS DISTINCT FROM %s
                  AND EXISTS (
                      SELECT 1 FROM (
                          SELECT run_id, state FROM runs
                          WHERE project_id = sessions.project_id AND task_id = sessions.task_id AND state IS NOT NULL
                          ORDER BY created_at DESC, run_id DESC LIMIT 1
                      ) AS latest
                      WHERE latest.run_id = %s AND latest.state IN ('finished', 'failed', 'outcome_unknown')
                  )
                """,
                (run_id, session_id, run_id, run_id),
            )

    def enable_preview(self, session_id: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "UPDATE project_sessions SET preview_enabled = true WHERE session_id = %s",
                (session_id,),
            )

    def attach(self, session_id: str, project_id: str, task_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                """
                UPDATE project_sessions SET task_id = %s
                WHERE session_id = %s AND project_id = %s AND (task_id IS NULL OR task_id = %s)
                RETURNING *
                """,
                (task_id, session_id, project_id, task_id),
            ).fetchone()

    def turns(self, project_id: str, task_id: str, *, offset: int = 0, limit: int = 21):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                _TURNS + " ORDER BY run.created_at DESC, run.run_id DESC LIMIT %s OFFSET %s",
                (project_id, task_id, limit, offset),
            ).fetchall()

    def context(self, project_id: str, task_id: str, run_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                _TURNS + """
                AND run.state = 'finished' AND reply.text IS NOT NULL
                AND (run.created_at, run.run_id) < (
                    SELECT created_at, run_id FROM runs WHERE run_id = %s
                )
                ORDER BY run.created_at DESC, run.run_id DESC LIMIT 5
                """,
                (project_id, task_id, run_id),
            ).fetchall()
