import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import patch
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

    def test_saved_task_attachments_are_scoped_by_project_and_task(self) -> None:
        from agent_control.postgres_task_attachments import PostgresTaskAttachmentStore

        uploads = PostgresTaskAttachmentStore(self.isolated_dsn)
        uploads.save("project-a", "task-0001", {"note.txt": b"first"})
        uploads.save("project-b", "task-0001", {"note.txt": b"second"})
        uploads.save("project-a", "task-0001", {"note.txt": b"first"})
        self.assertEqual(uploads.read("project-a", "task-0001"), {"note.txt": b"first"})
        self.assertEqual(uploads.read("project-b", "task-0001"), {"note.txt": b"second"})
        self.assertEqual(uploads.read("project-a", "task-0002"), {})
        self.assertEqual(self.store.latest_task_runs("project-a", ["task-0001"]), {})

    def test_conversation_includes_legacy_reply_and_keeps_project_boundaries(self) -> None:
        from psycopg.errors import UniqueViolation

        from agent_control.postgres_conversations import PostgresConversationStore

        sessions = PostgresConversationStore(self.isolated_dsn)
        sessions.create("session-a", "project-a")
        sessions.create("session-b", "project-a")
        sessions.create("session-c", "project-b")
        self.assertIsNone(sessions.get("session-a")["task_id"])
        self.assertIsNone(sessions.attach("session-a", "project-b", "task-0001"))
        self.assertIsNotNone(sessions.attach("session-a", "project-a", "task-0001"))
        with self.assertRaises(UniqueViolation):
            sessions.attach("session-b", "project-a", "task-0001")
        self.assertIsNotNone(sessions.attach("session-c", "project-b", "task-0001"))
        self.assertIsNone(sessions.attach("session-a", "project-a", "task-0002"))
        for project, run_id, reply in (("project-a", "legacy", "first reply"), ("project-b", "other", "private")):
            self.store.enqueue_run(
                run_id, agent_id="codex", project_id=project, task_id="task-0001", host_id="mac-a",
                instruction="Analyse", request_scope=f"owner:submit:{project}", idempotency_key=run_id,
            )
            claimed = self.store.claim_next_run("mac-a", "worker-a", project_ids=[project])
            self.assertEqual(claimed["run_id"], run_id)
            self.store.set_claimed_run_state(run_id, "worker-a", "active")
            self.store.set_claimed_run_state(run_id, "worker-a", "finished", reply=reply)
        self.assertEqual([row["session_id"] for row in sessions.list(["project-a"], attention_only=True)], ["session-a"])
        sessions.mark_seen("session-a", "other")
        self.assertEqual([row["session_id"] for row in sessions.list(["project-a"], attention_only=True)], ["session-a"])
        sessions.mark_seen("session-a", "legacy")
        self.assertEqual(sessions.list(["project-a"], attention_only=True), [])
        self.store.enqueue_run(
            "follow-up", agent_id="codex", project_id="project-a", task_id="task-0001", host_id="mac-a",
            instruction="Continue", request_scope="owner:message:session-a", idempotency_key="send",
        )
        self.assertEqual([row["run_id"] for row in sessions.turns("project-a", "task-0001")], ["follow-up", "legacy"])
        self.assertEqual([row["reply"] for row in sessions.context("project-a", "task-0001", "follow-up")], ["first reply"])
        self.assertEqual({row["session_id"] for row in sessions.list(["project-b"])}, {"session-c"})
        self.assertEqual(self.store.claim_next_run("mac-a", "worker-a")["run_id"], "follow-up")
        self.store.set_claimed_run_state("follow-up", "worker-a", "failed")
        sessions.mark_seen("session-a", "legacy")
        self.assertEqual(sessions.list(["project-a"], attention_only=True)[0]["state"], "failed")
        sessions.mark_seen("session-a", "follow-up")
        self.assertEqual(sessions.list(["project-a"], attention_only=True), [])

        sessions.set_lifecycle("session-a", "closed")
        self.assertEqual(sessions.list(["project-a"], closed=True)[0]["session_id"], "session-a")
        self.assertEqual(sessions.inbox_counts(["project-a"])["pending_count"], 0)
        self.assertIsNone(sessions.attach("session-a", "project-a", "task-0001"))
        sessions.set_lifecycle("session-a", "open")
        self.assertEqual(sessions.get("session-a")["task_id"], "task-0001")
        sessions.set_lifecycle("session-a", "deleted")
        sessions.create("session-a", "project-a")
        self.assertIsNone(sessions.get("session-a"))
        self.assertIsNotNone(sessions.attach("session-b", "project-a", "task-0001"))
        self.assertEqual(sessions.turns("project-a", "task-0001")[0]["run_id"], "follow-up")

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

    def test_worktree_write_decision_never_updates_agent_or_run_permissions(self) -> None:
        from agent_control.postgres import IdempotencyConflict
        from agent_control.postgres_conversations import PostgresConversationStore
        from agent_control.postgres_decisions import DecisionStale, InvalidDecisionAnswer, PostgresDecisionStore

        sessions = PostgresConversationStore(self.isolated_dsn)
        decisions = PostgresDecisionStore(self.isolated_dsn)
        sessions.create("session-a", "project-a")
        sessions.attach("session-a", "project-a", "task-0001")
        scope = {
            "agent_id": "agent-a", "project_id": "project-a", "task_id": "task-0001",
            "host_id": "mac-a", "instruction": "Update README", "request_scope": "owner:message:session-a",
        }

        def start(run_id):
            self.store.enqueue_run(run_id, idempotency_key=run_id, **scope)
            self.store.claim_next_run("mac-a", "worker-a")
            self.store.set_claimed_run_state(run_id, "worker-a", "active")

        choices = {"decline": "Continue without write access", "end_turn": "End this turn"}
        start("read-only")
        decisions.open_question(
            "write-request", run_id="read-only", question="Editing README requires write access.",
            options=choices, kind="worktree_write",
        )
        self.assertEqual(sessions.list(["project-a"], attention_only=True)[0]["inbox_reason"], "permission_required")
        self.assertEqual(sessions.inbox_counts(["project-a"])["action_required_count"], 1)
        self.assertEqual(decisions.open_for_run("read-only")["kind"], "worktree_write")
        with self.assertRaises(InvalidDecisionAnswer):
            decisions.answer("write-request", run_id="read-only", idempotency_key="invalid", option_id="grant")
        answer = {"run_id": "read-only", "idempotency_key": "owner-answer", "option_id": "end_turn"}
        first = decisions.answer("write-request", **answer)
        self.assertEqual(decisions.answer("write-request", **answer), first)
        with self.assertRaises(IdempotencyConflict):
            decisions.answer("write-request", **{**answer, "option_id": "decline"})
        with self.assertRaises(DecisionStale):
            decisions.answer("write-request", **{**answer, "idempotency_key": "later"})
        self.assertEqual(self.store.get_agent("agent-a")["permissions"], {})
        self.assertEqual(sessions.inbox_counts(["project-a"])["action_required_count"], 0)

        self.store.update_permissions("agent-a", 1, {"worktree_write": True}, idempotency_key="settings")
        self.assertEqual(self.store.get_run("read-only")["permissions_snapshot"], {})
        self.store.set_claimed_run_state("read-only", "worker-a", "active")
        self.store.set_claimed_run_state("read-only", "worker-a", "finished")
        start("writable")
        self.assertEqual(self.store.get_run("writable")["permissions_snapshot"], {"worktree_write": True})
        with self.assertRaises(DecisionStale):
            decisions.open_question(
                "unneeded-request", run_id="writable", question="Write access?",
                options=choices, kind="worktree_write",
            )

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
            "attachments": {"note.txt": b"attachment test"},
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
            self.assertIsNone(self.store.claim_next_run("mac-a", "worker-unconnected-project", project_ids=["other"]))

            changed = {**request, "instruction": "Read a different file"}
            with self.assertRaises(IdempotencyConflict):
                self.store.enqueue_run("run-conflict", task_id="task-conflict", **changed)
            changed_file = {**request, "attachments": {"note.txt": b"changed attachment"}}
            with self.assertRaises(IdempotencyConflict):
                self.store.enqueue_run("run-conflict", task_id="task-conflict", **changed_file)

            self.store.update_permissions("agent-a", 1, {"worktree_write": True})
            claims = [row for row in pool.map(claim, ("worker-1", "worker-2")) if row is not None]

        self.assertEqual(len(claims), 1)
        claimed = claims[0]
        self.assertEqual(claimed["run_id"], first["run_id"])
        self.assertEqual(claimed["state"], "starting")
        self.assertIn(claimed["claimed_by"], {"worker-1", "worker-2"})
        self.assertEqual(claimed["permissions_version"], 1)
        self.assertEqual(claimed["permissions_snapshot"], {})
        self.assertEqual(self.store.run_attachments(claimed["run_id"]), request["attachments"])
        self.assertIsNone(self.store.claim_next_run("mac-a", "worker-after-restart"))
        replay = self.store.enqueue_run("run-retry", task_id="task-retry", **request)
        self.assertEqual(replay["run_id"], first["run_id"])
        self.assertEqual(replay["claimed_by"], claimed["claimed_by"])
        events = PostgresEventStore(self.isolated_dsn).read_after(0, project_id="project-a")
        self.assertEqual([event["data"]["state"] for event in events], ["queued", "starting"])
        self.assertTrue(all(event["run_id"] == first["run_id"] for event in events))

    def test_canceling_queued_runs_preserves_the_claimed_and_unrelated_runs(self) -> None:
        store = self.store
        for run_id, task_id in (("live", "one"), ("queued", "one"), ("other", "two")):
            store.enqueue_run(
                run_id, agent_id="codex", project_id="project-a", task_id=task_id, host_id="mac-a",
                instruction="Read the README", request_scope="owner:start:project-a", idempotency_key=run_id,
            )
        self.assertEqual(store.claim_next_run("mac-a", "worker-a")["run_id"], "live")
        store.set_claimed_run_state("live", "worker-a", "active")
        with self.assertRaises(RuntimeError):
            store.request_task_setup_stop("project-a", "one")
        with self.assertRaises(RuntimeError), store.cancel_pending_task_runs("project-a", "one"):
            self.fail("A claimed run must block closing the task.")
        self.assertEqual(store.get_run("queued")["state"], "queued")
        store.set_claimed_run_state("live", "worker-a", "failed")
        store.claim_next_run("mac-a", "worker-a")
        store.request_task_setup_stop("project-a", "one")
        self.assertTrue(store.setup_stop_requested("queued", "worker-a"))
        with self.assertRaises(RuntimeError):
            store.set_claimed_run_state("queued", "worker-a", "active")
        store.finish_setup_stop("queued")
        with store.cancel_pending_task_runs("project-a", "one"):
            pass
        self.assertEqual(store.get_run("queued")["state"], "stopped")
        self.assertEqual(store.get_run("other")["state"], "queued")
        self.assertEqual(store.get_run("live")["state"], "failed")

    def test_worker_recovery_preserves_queued_and_finished_runs(self) -> None:
        from agent_control.postgres_events import PostgresEventStore

        store = self.store

        def enqueue(run_id, host_id="mac-a"):
            store.enqueue_run(
                run_id, agent_id="codex", project_id="project-a", task_id=run_id,
                host_id=host_id, instruction="Read the README",
                request_scope="owner:start:project-a", idempotency_key=run_id,
            )

        for state in ("finished", "active", "starting"):
            enqueue(state)
            self.assertEqual(store.claim_next_run("mac-a", "worker-a")["run_id"], state)
            if state != "starting":
                with self.assertRaises(RuntimeError):
                    store.set_claimed_run_state(state, "worker-b", "active")
                store.set_claimed_run_state(state, "worker-a", "active")
            if state == "finished":
                with self.assertRaises(RuntimeError):
                    store.bind_herdr_terminal(state, "worker-b", "t13", 100)
                store.bind_herdr_terminal(state, "worker-a", "t13", 100)
                with self.assertRaises(RuntimeError):
                    store.bind_herdr_terminal(state, "worker-a", "t14", 101)
                store.set_claimed_run_state(state, "worker-a", "finished")
        enqueue("queued")
        enqueue("other-host", "mac-b")
        store.claim_next_run("mac-b", "worker-b")

        with store.worker_host_lock("mac-a"):
            with self.assertRaises(RuntimeError), store.worker_host_lock("mac-a"):
                self.fail("A concurrent connection acquired the same host queue.")
            with store.worker_host_lock("mac-b"):
                self.assertEqual(store.recover_interrupted_runs("mac-a"), 2)
        with store.worker_host_lock("mac-a"):
            self.assertEqual(store.recover_interrupted_runs("mac-a"), 0)
        self.assertEqual(store.get_run("finished")["state"], "finished")
        self.assertEqual(store.get_run("finished")["herdr_terminal"], "t13")
        self.assertEqual(store.get_run("finished")["herdr_created_ms"], 100)
        self.assertEqual(store.get_run("other-host")["state"], "starting")
        self.assertEqual(store.get_run("starting")["state"], "outcome_unknown")
        self.assertEqual(store.get_run("active")["state"], "outcome_unknown")
        with self.assertRaises(RuntimeError):
            store.set_claimed_run_state("active", "worker-a", "finished")
        self.assertEqual(store.claim_next_run("mac-a", "worker-after-restart")["run_id"], "queued")
        self.assertIsNone(store.claim_next_run("mac-a", "worker-after-restart"))
        events = PostgresEventStore(self.isolated_dsn).read_after(0, project_id="project-a")
        binding = next(row for row in events if row["type"] == "run.herdr_terminal_bound")
        self.assertEqual(binding["data"], {"address": "t13", "created_ms": 100})
        self.assertEqual(
            [row["data"]["state"] for row in events if row["run_id"] == "active"],
            ["queued", "starting", "active", "outcome_unknown"],
        )

    @unittest.skipUnless(os.environ.get("AGC_TEST_WORKER_DOCKER") == "1", "Requires Docker and the runner images")
    def test_worker_executes_sandboxed_probe_in_a_disposable_repository(self) -> None:
        from agent_control import worker
        from agent_control.controller import Controller
        from agent_control.paths import project_root
        from agent_control.projects import ProjectRegistry
        from agent_control.runners import build_agent_invocation

        subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], check=True)
        with TemporaryDirectory(prefix="agc-worker-live-") as directory:
            root = Path(directory).resolve()
            repository = root / "repository"
            state = root / "state"
            subprocess.run(["git", "init", "-q", "-b", "main", repository], check=True)
            marker = f"WORKER-PROBE-{uuid4().hex}"
            (repository / "README.md").write_text(f"{marker}\n", encoding="utf-8")
            subprocess.run(["git", "-C", repository, "add", "README.md"], check=True)
            subprocess.run([
                "git", "-C", repository, "-c", "user.name=Worker Probe", "-c", "user.email=probe@example.invalid",
                "commit", "-qm", "Initial probe",
            ], check=True)
            project = ProjectRegistry(state).attach(repository)
            task = project.create("Read the test README.", agent="codex")
            cli = [sys.executable, "-m", "agent_control.worker"]
            env = {
                **os.environ, "AGENT_CONTROL_HOME": str(state), "ENV_WORKING_FOLDER": str(root),
                "AGC_POSTGRES_DSN": self.isolated_dsn, "AGC_HOST_ID": f"probe-{uuid4().hex}",
            }
            enqueue = [*cli, "enqueue", project.project_id, task["id"]]
            queued = json.loads(subprocess.check_output(enqueue, env=env, cwd=project_root()))
            self.assertEqual(queued["state"], "queued")
            self.assertEqual(json.loads(subprocess.check_output(enqueue, env=env, cwd=project_root())), queued)
            work = ["work", "--once"]
            herdr = os.environ.get("AGC_TEST_HERDR")
            if herdr:
                work.extend(["--herdr", herdr])
            run = self.store.get_run(queued["run_id"])
            scope = build_agent_invocation("codex", str(repository), run=run)["command"][3]
            agent_command = Controller.agent_command
            probe = ["/bin/cat", "/workspace/README.md"]
            probe_output = []
            deadline = monotonic() + 60

            def use_probe(controller, task_id, **kwargs):
                invocation = agent_command(controller, task_id, **kwargs)
                if kwargs["args"][0] == "exec":
                    command = invocation["command"]
                    invocation["command"] = [*command[:command.index("--") + 1], *probe]
                return invocation

            def run_without_login(command, **_options):
                payload = command[command.index("--") + 1:]
                if payload == ["codex", "login", "--device-auth"]:
                    return 0
                self.assertEqual(payload, probe)
                result = subprocess.run(
                    command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False,
                )
                probe_output.append(result.stdout + result.stderr)
                return result.returncode

            def wait_for_probe(seconds):
                if monotonic() >= deadline:
                    raise RuntimeError("The Herdr sandbox probe did not exit within 60 seconds.")
                sleep(seconds)

            worker_output = StringIO()
            try:
                with (
                    patch.dict(os.environ, env),
                    patch.object(Controller, "agent_command", use_probe),
                    patch.object(worker, "_run_command", side_effect=run_without_login) as execute,
                    patch("agent_control.herdr.sleep", side_effect=wait_for_probe),
                    redirect_stdout(worker_output),
                ):
                    self.assertEqual(worker.main(work), 0)
                    self.assertEqual(execute.call_args_list[0].args[0][-2:], ["login", "--device-auth"])
            finally:
                subprocess.run(["docker", "volume", "rm", f"agent-codex-run-{scope}"], check=False)
            completed = self.store.get_run(queued["run_id"])
            self.assertEqual(completed["state"], "finished", worker_output.getvalue() + "".join(probe_output))
            worktree = project.get(task["id"])["worktree"]
            self.assertEqual(subprocess.check_output(["git", "-C", worktree, "status", "--porcelain"]), b"")
            if herdr:
                self.assertIsNotNone(completed["herdr_created_ms"])
                output = subprocess.check_output([herdr, "read", completed["herdr_terminal"]], text=True, timeout=15)
                self.assertIn(marker, output)
            else:
                self.assertIn(marker, "".join(probe_output))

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
