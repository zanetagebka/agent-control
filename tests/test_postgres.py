import os
import unittest
from uuid import uuid4


@unittest.skipUnless(os.environ.get("AGC_TEST_POSTGRES_DSN"), "Requires a PostgreSQL test database")
class PostgresStoreTests(unittest.TestCase):
    def test_settings_and_run_snapshots_persist_independently(self) -> None:
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        from agent_control.postgres import PermissionsVersionMismatch, PostgresStore

        dsn = os.environ["AGC_TEST_POSTGRES_DSN"]
        schema_name = f"agc_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            isolated_dsn = make_conninfo(dsn, options=f"-c search_path={schema_name}")
            store = PostgresStore(isolated_dsn)
            store.migrate()
            store.register_agent("agent-a", "codex")
            store.register_agent("agent-b", "codex")
            store.update_permissions("agent-a", 1, {"worktree_write": True})
            run_scope = {
                "agent_id": "agent-a",
                "project_id": "project-a",
                "task_id": "task-0001",
                "host_id": "mac-a",
            }
            store.create_run("run-before-change", **run_scope)

            reopened = PostgresStore(isolated_dsn)
            reopened.migrate()
            self.assertEqual(reopened.update_permissions("agent-a", 2, {"worktree_write": False}), 3)
            with self.assertRaises(PermissionsVersionMismatch):
                store.update_permissions("agent-a", 2, {"worktree_write": True})
            later_run = reopened.create_run("run-after-change", **run_scope)

            self.assertEqual(reopened.get_agent("agent-b")["permissions"], {})
            self.assertEqual(reopened.get_agent("agent-b")["permissions_version"], 1)
            earlier_run = reopened.get_run("run-before-change")
            self.assertEqual(earlier_run["permissions_version"], 2)
            self.assertEqual(earlier_run["permissions_snapshot"], {"worktree_write": True})
            self.assertEqual(earlier_run["host_id"], "mac-a")
            self.assertEqual(later_run["permissions_version"], 3)
            self.assertEqual(later_run["permissions_snapshot"], {"worktree_write": False})
        finally:
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
