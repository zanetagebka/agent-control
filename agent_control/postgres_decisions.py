"""Persist questions and accept answers for the run that asked them."""

from collections.abc import Mapping

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event
from .postgres_runs import IdempotencyConflict


class DecisionStale(Exception):
    """The decision is no longer open for the requested run."""


class InvalidDecisionAnswer(ValueError):
    """The answer does not match the form of the question."""


class PostgresDecisionStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def open_question(
        self, decision_id: str, *, run_id: str, question: str,
        options: Mapping[str, str] | None = None, kind: str = "question",
    ):
        """Record a question from an active run and mark it as waiting."""
        if kind not in {"question", "worktree_write"}:
            raise ValueError("Unsupported decision kind")
        if not question.strip():
            raise ValueError("A question is required")
        if options is not None and (
            not options or any(not key or not label.strip() for key, label in options.items())
        ):
            raise ValueError("Options must have an ID and label")
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            run = connection.execute(
                """
                UPDATE runs SET state = 'waiting_for_decision'
                WHERE run_id = %s AND state = 'active'
                  AND (%s = 'question' OR permissions_snapshot->'worktree_write' IS DISTINCT FROM 'true'::jsonb)
                RETURNING run_id, agent_id, project_id, task_id
                """,
                (run_id, kind),
            ).fetchone()
            if run is None:
                raise DecisionStale(decision_id)
            decision = connection.execute(
                """
                INSERT INTO decisions (decision_id, run_id, question, options, kind)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING *
                """,
                (decision_id, run_id, question, Jsonb(dict(options)) if options is not None else None, kind),
            ).fetchone()
            append_event(connection, "run.state_changed", {"state": "waiting_for_decision"}, **run)
            event = "permission_required" if kind == "worktree_write" else "decision_required"
            append_event(connection, event, {"decision_id": decision_id, "kind": kind}, **run)
            return decision

    def answer(
        self,
        decision_id: str,
        *,
        run_id: str,
        idempotency_key: str,
        option_id: str | None = None,
        text: str | None = None,
    ):
        if not idempotency_key or (option_id is None) == (text is None):
            raise InvalidDecisionAnswer("A request key and exactly one answer are required")
        response = {"option_id": option_id} if option_id is not None else {"text": text}

        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            # Use the same lock order as open_question, including when a worker stops the run.
            run = connection.execute(
                "SELECT run_id, state, agent_id, project_id, task_id FROM runs WHERE run_id = %s FOR UPDATE",
                (run_id,),
            ).fetchone()
            decision = connection.execute(
                "SELECT * FROM decisions WHERE decision_id = %s AND run_id = %s FOR UPDATE",
                (decision_id, run_id),
            ).fetchone()
            if run is None or decision is None:
                raise DecisionStale(decision_id)
            if decision["answer_key"] == idempotency_key:
                if decision["answer"] != response:
                    raise IdempotencyConflict(idempotency_key)
                return decision
            if decision["state"] != "open" or run["state"] != "waiting_for_decision":
                raise DecisionStale(decision_id)

            choices = decision["options"]
            if choices is None:
                if text is None or not text.strip():
                    raise InvalidDecisionAnswer("This question requires text")
            elif option_id not in choices:
                raise InvalidDecisionAnswer("This question requires one of its listed options")

            answered = connection.execute(
                """
                UPDATE decisions
                SET state = 'answered', answer = %s, answer_key = %s, answered_at = clock_timestamp()
                WHERE decision_id = %s
                RETURNING *
                """,
                (Jsonb(response), idempotency_key, decision_id),
            ).fetchone()
            # The worker leaves the waiting state after it delivers the answer.
            append_event(
                connection,
                "decision.answered",
                {"decision_id": decision_id},
                run_id=run_id,
                project_id=run["project_id"],
                task_id=run["task_id"],
                agent_id=run["agent_id"],
            )
            return answered

    def mark_stale(self, decision_id: str, *, run_id: str) -> bool:
        """Invalidate an open question when its adapter no longer accepts an answer."""
        with psycopg.connect(self.dsn) as connection:
            return connection.execute(
                """
                UPDATE decisions SET state = 'stale'
                WHERE decision_id = %s AND run_id = %s AND state = 'open'
                """,
                (decision_id, run_id),
            ).rowcount == 1

    def selected_option(self, decision_id: str, *, run_id: str) -> str | None:
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute(
                "SELECT answer->>'option_id' FROM decisions WHERE decision_id = %s AND run_id = %s AND state = 'answered'",
                (decision_id, run_id),
            ).fetchone()
            return row[0] if row else None

    def open_for_run(self, run_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                """
                SELECT decisions.decision_id, decisions.run_id, decisions.question, decisions.options, decisions.kind, runs.agent_id
                FROM decisions JOIN runs USING (run_id)
                WHERE run_id = %s AND runs.state = 'waiting_for_decision' AND decisions.state = 'open'
                ORDER BY decisions.created_at, decision_id LIMIT 1
                """,
                (run_id,),
            ).fetchone()

    def list_open(self, project_id: str):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                """
                SELECT decisions.* FROM decisions
                JOIN runs USING (run_id)
                WHERE runs.project_id = %s AND runs.state = 'waiting_for_decision' AND decisions.state = 'open'
                ORDER BY decisions.created_at, decision_id
                """,
                (project_id,),
            ).fetchall()
