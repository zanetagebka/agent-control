import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4


@unittest.skipUnless(os.environ.get("AGC_TEST_POSTGRES_DSN"), "Requires a PostgreSQL test database")
class PostgresStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        from agent_control.postgres import PostgresStore

        dsn = os.environ["AGC_TEST_POSTGRES_DSN"]
        schema_name = f"agc_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

        def drop_schema() -> None:
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

        self.addCleanup(drop_schema)
        self.isolated_dsn = make_conninfo(dsn, options=f"-c search_path={schema_name}")
        self.store = PostgresStore(self.isolated_dsn)
        self.store.migrate()
        self.store.register_agent("agent-a", "codex")
        self.store.register_agent("agent-b", "codex")

    def test_settings_and_run_snapshots_persist_independently(self) -> None:
        from agent_control.postgres import PermissionsVersionMismatch, PostgresStore

        store = self.store
        store.update_permissions("agent-a", 1, {"worktree_write": True})
        run_scope = {
            "agent_id": "agent-a",
            "project_id": "project-a",
            "task_id": "task-0001",
            "host_id": "mac-a",
        }
        store.create_run("run-before-change", **run_scope)

        reopened = PostgresStore(self.isolated_dsn)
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

    def test_permission_requests_replay_across_connections(self) -> None:
        from agent_control.postgres import IdempotencyConflict, PermissionsVersionMismatch, PostgresStore
        from agent_control.postgres_events import PostgresEventStore

        self.store.migrate()
        self.assertEqual(self.store.get_agent("codex")["permissions"], {})
        start = Barrier(2, timeout=5)

        def update():
            store = PostgresStore(self.isolated_dsn)
            start.wait()
            return store.update_permissions("agent-a", 1, {"worktree_write": True}, idempotency_key="save")

        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(update) for _ in range(2)]
            self.assertEqual([request.result() for request in requests], [2, 2])

        with self.assertRaises(IdempotencyConflict):
            self.store.update_permissions("agent-a", 1, {"worktree_write": False}, idempotency_key="save")
        with self.assertRaises(PermissionsVersionMismatch):
            self.store.update_permissions("agent-a", 1, {"worktree_write": True}, idempotency_key="stale")
        self.assertEqual(self.store.update_permissions("agent-b", 1, {"worktree_write": False}, idempotency_key="save"), 2)
        self.assertEqual(self.store.update_permissions("agent-a", 2, {"worktree_write": False}, idempotency_key="later"), 3)
        self.assertEqual(self.store.update_permissions("agent-a", 1, {"worktree_write": True}, idempotency_key="save"), 2)
        events = PostgresEventStore(self.isolated_dsn).read_after(0, agent_id="agent-a")
        self.assertEqual([event["data"]["permissions_version"] for event in events], [2, 3])

    def test_enqueue_and_claim_are_safe_across_connections(self) -> None:
        from agent_control.postgres import IdempotencyConflict, PostgresStore
        from agent_control.postgres_events import PostgresEventStore

        enqueue_start = Barrier(2, timeout=5)
        claim_start = Barrier(2, timeout=5)
        request = {
            "agent_id": "agent-a",
            "project_id": "project-a",
            "host_id": "mac-a",
            "instruction": "Read the project README",
            "request_scope": "owner:start:project-a",
            "idempotency_key": "request-1",
        }

        def enqueue(index: int):
            store = PostgresStore(self.isolated_dsn)
            enqueue_start.wait()
            return store.enqueue_run(f"run-{index}", task_id=f"task-{index}", **request)

        def claim(worker_id: str):
            store = PostgresStore(self.isolated_dsn)
            claim_start.wait()
            return store.claim_next_run("mac-a", worker_id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(enqueue, (1, 2))
            self.assertEqual(first["run_id"], second["run_id"])
            self.assertEqual(first["task_id"], second["task_id"])
            self.assertEqual(first["state"], "queued")
            self.assertIsNone(self.store.claim_next_run("mac-b", "worker-other-host"))

            changed = {**request, "instruction": "Read a different file"}
            with self.assertRaises(IdempotencyConflict):
                self.store.enqueue_run("run-conflict", task_id="task-conflict", **changed)

            self.store.update_permissions("agent-a", 1, {"worktree_write": True})
            claims = [row for row in pool.map(claim, ("worker-1", "worker-2")) if row is not None]

        self.assertEqual(len(claims), 1)
        claimed = claims[0]
        self.assertEqual(claimed["run_id"], first["run_id"])
        self.assertEqual(claimed["state"], "starting")
        self.assertIn(claimed["claimed_by"], {"worker-1", "worker-2"})
        self.assertEqual(claimed["permissions_version"], 1)
        self.assertEqual(claimed["permissions_snapshot"], {})
        self.assertIsNone(self.store.claim_next_run("mac-a", "worker-after-restart"))
        replay = self.store.enqueue_run("run-retry", task_id="task-retry", **request)
        self.assertEqual(replay["run_id"], first["run_id"])
        self.assertEqual(replay["claimed_by"], claimed["claimed_by"])
        events = PostgresEventStore(self.isolated_dsn).read_after(0, project_id="project-a")
        self.assertEqual([event["data"]["state"] for event in events], ["queued", "starting"])
        self.assertTrue(all(event["run_id"] == first["run_id"] for event in events))

    def test_event_cursor_cannot_skip_a_concurrent_uncommitted_event(self) -> None:
        import psycopg

        from agent_control.postgres_events import PostgresEventStore, append_event

        events = PostgresEventStore(self.isolated_dsn)
        writer_ready = Event()

        def append_second() -> int:
            with psycopg.connect(self.isolated_dsn) as connection:
                writer_ready.set()
                return append_event(connection, "agent.message", {"text": "Second"}, agent_id="agent-a")

        with ThreadPoolExecutor(max_workers=1) as pool:
            with psycopg.connect(self.isolated_dsn) as connection:
                first_id = append_event(connection, "agent.message", {"text": "First"}, agent_id="agent-a")
                second = pool.submit(append_second)
                self.assertTrue(writer_ready.wait(timeout=5))
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.25)
                self.assertEqual(events.read_after(0, agent_id="agent-a"), [])

            second_id = second.result(timeout=5)

        self.assertGreater(second_id, first_id)
        first_page = events.read_after(0, agent_id="agent-a", limit=1)
        self.assertEqual([event["event_id"] for event in first_page], [first_id])
        resumed = events.read_after(first_page[0]["event_id"], agent_id="agent-a")
        self.assertEqual([event["event_id"] for event in resumed], [second_id])
        self.assertEqual(events.read_after(0, agent_id="agent-b"), [])

    def test_decisions_are_scoped_to_the_run_and_accept_one_answer(self) -> None:
        import psycopg

        from agent_control.postgres import IdempotencyConflict
        from agent_control.postgres_decisions import DecisionStale, InvalidDecisionAnswer, PostgresDecisionStore
        from agent_control.postgres_events import PostgresEventStore

        for run_id, task_id in (("run-1", "task-1"), ("run-2", "task-2"), ("run-3", "task-3")):
            self.store.create_run(
                run_id, agent_id="agent-a", project_id="project-a", task_id=task_id, host_id="mac-a"
            )
        with psycopg.connect(self.isolated_dsn) as connection:
            connection.execute("UPDATE runs SET state = 'active'")

        decisions = PostgresDecisionStore(self.isolated_dsn)
        decisions.open_question(
            "decision-1", run_id="run-1", question="Which menu should remain?",
            options={"keep": "Keep current", "replace": "Replace"},
        )
        decisions.open_question("decision-2", run_id="run-2", question="What label should I use?")
        with self.assertRaises(DecisionStale):
            decisions.answer("decision-1", run_id="run-2", idempotency_key="wrong-run", option_id="keep")
        with self.assertRaises(InvalidDecisionAnswer):
            decisions.answer("decision-1", run_id="run-1", idempotency_key="wrong-option", option_id="missing")
        with self.assertRaises(InvalidDecisionAnswer):
            decisions.answer("decision-2", run_id="run-2", idempotency_key="wrong-form", option_id="keep")
        self.assertEqual(len(decisions.list_open("project-a")), 2)
        self.assertEqual(decisions.list_open("other-project"), [])

        start = Barrier(2, timeout=5)

        def answer(option_id: str):
            start.wait()
            try:
                return decisions.answer("decision-1", run_id="run-1", idempotency_key=option_id, option_id=option_id)
            except DecisionStale:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = [decision for decision in pool.map(answer, ("keep", "replace")) if decision is not None]
        self.assertEqual(len(accepted), 1)
        winner = accepted[0]
        self.assertEqual(winner["state"], "answered")
        request = {"run_id": "run-1", "idempotency_key": winner["answer_key"]}
        self.assertEqual(decisions.answer("decision-1", **request, **winner["answer"]), winner)
        with self.assertRaises(IdempotencyConflict):
            decisions.answer("decision-1", **request, text="Different answer")
        self.assertEqual(self.store.get_run("run-1")["state"], "waiting_for_decision")

        self.assertTrue(decisions.mark_stale("decision-2", run_id="run-2"))
        with self.assertRaises(DecisionStale):
            decisions.answer("decision-2", run_id="run-2", idempotency_key="late", text="New label")
        self.assertEqual(decisions.list_open("project-a"), [])

        decisions.open_question("decision-3", run_id="run-3", question="What label should I use?")
        written = decisions.answer("decision-3", run_id="run-3", idempotency_key="label", text="New label")
        self.assertEqual(written["answer"], {"text": "New label"})

        events = PostgresEventStore(self.isolated_dsn).read_after(0, project_id="project-a")
        answers = [event for event in events if event["type"] == "decision.answered"]
        self.assertEqual([(event["run_id"], event["data"]) for event in answers], [
            ("run-1", {"decision_id": "decision-1"}),
            ("run-3", {"decision_id": "decision-3"}),
        ])
