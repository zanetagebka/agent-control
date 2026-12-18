"""Store agent settings and permission changes."""

from collections.abc import Mapping

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_events import append_event
from .postgres_runs import IdempotencyConflict


class PermissionsVersionMismatch(Exception):
    """The settings changed since the caller last read them."""


class PostgresAgentStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def list_agents(self) -> list[dict]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute("SELECT * FROM agents ORDER BY agent_id").fetchall()

    def register_agent(self, agent_id: str, adapter: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO agents (agent_id, adapter) VALUES (%s, %s)",
                (agent_id, adapter),
            )

    def get_agent(self, agent_id: str) -> dict | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT * FROM agents WHERE agent_id = %s", (agent_id,)
            ).fetchone()

    def update_permissions(
        self,
        agent_id: str,
        expected_version: int,
        changes: Mapping[str, bool],
        *,
        idempotency_key: str | None = None,
    ) -> int:
        if not changes or any(not key or type(value) is not bool for key, value in changes.items()):
            raise ValueError("Permission changes must contain named boolean toggles")
        changes = dict(changes)
        with psycopg.connect(self.dsn) as connection:
            agent = connection.execute(
                "SELECT permissions_version FROM agents WHERE agent_id = %s FOR NO KEY UPDATE",
                (agent_id,),
            ).fetchone()
            if agent is None:
                raise KeyError(agent_id)

            if idempotency_key is not None:
                previous = connection.execute(
                    """
                    SELECT expected_version, changes, permissions_version
                    FROM permission_requests WHERE agent_id = %s AND idempotency_key = %s
                    """,
                    (agent_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    old_version, old_changes, result = previous
                    if (expected_version, changes) != (old_version, old_changes):
                        raise IdempotencyConflict(idempotency_key)
                    return result

            if agent[0] != expected_version:
                raise PermissionsVersionMismatch(agent_id)
            version = expected_version + 1
            connection.execute(
                """
                UPDATE agents SET permissions = permissions || %s, permissions_version = %s
                WHERE agent_id = %s
                """,
                (Jsonb(changes), version, agent_id),
            )
            if idempotency_key is not None:
                connection.execute(
                    """
                    INSERT INTO permission_requests (agent_id, idempotency_key, expected_version, changes, permissions_version)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (agent_id, idempotency_key, expected_version, Jsonb(changes), version),
                )
            append_event(connection, "permissions.changed", {"permissions_version": version}, agent_id=agent_id)
            return version
