"""Persist uploads attached to saved project tasks."""

import psycopg


class PostgresTaskAttachmentStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def save(self, project_id: str, task_id: str, files: dict[str, bytes]) -> None:
        if not files:
            return
        with psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO task_attachments (project_id, task_id, file_name, content)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (project_id, task_id, file_name) DO NOTHING
                """,
                [(project_id, task_id, name, content) for name, content in files.items()],
            )

    def read(self, project_id: str, task_id: str) -> dict[str, bytes]:
        with psycopg.connect(self.dsn) as connection:
            return dict(connection.execute(
                """
                SELECT file_name, content FROM task_attachments
                WHERE project_id = %s AND task_id = %s ORDER BY file_name
                """,
                (project_id, task_id),
            ))
