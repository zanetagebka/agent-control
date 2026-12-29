import subprocess
import signal
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, call, patch

from agent_control.project_folders import ProjectFolders
from agent_control.projects import ProjectRegistry
from agent_control.worker import _run_command, enqueue_task, process_next_run, retry_task_setup


class WorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="agc-worker-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        approved = root / "approved"
        repository = approved / "project"
        repository.mkdir(parents=True)
        self.folders = ProjectFolders(approved)
        subprocess.run(["git", "init", "-q", "-b", "main", repository], check=True)
        subprocess.run([
            "git", "-C", repository, "-c", "user.name=Worker Test", "-c", "user.email=worker@example.invalid",
            "commit", "-qm", "Initial", "--allow-empty",
        ], check=True)
        self.registry = ProjectRegistry(root / "state")
        self.project = self.registry.attach(repository)
        self.task = self.project.create("Read the task files", agent="codex")
        self.repository = repository
        self.store = Mock()
        self.claim = {
            "run_id": "run-one", "task_id": self.task["id"], "project_id": self.project.project_id,
            "agent_id": "codex", "instruction": "Read the task files", "permissions_snapshot": {},
        }
        self.store.claim_next_run.return_value = self.claim
        self.store.setup_stop_requested.return_value = False

    def process(self, *, herdr=None, project_connections=None):
        return process_next_run(
            self.store, self.registry, self.folders, "mac-a", "worker-a", herdr=herdr,
            project_connections=project_connections,
        )

    @patch("agent_control.worker._run_command", return_value=0)
    def test_worktree_scope_and_permissions_come_from_the_claim(self, execute) -> None:
        for write_access in (False, True):
            task = self.project.create("Read the task files", agent="codex")
            self.claim.update(task_id=task["id"], run_id=f"run-{task['id']}")
            self.claim["permissions_snapshot"] = {"worktree_write": write_access}
            with self.subTest(write_access=write_access):
                self.assertTrue(self.process())
                self.store.claim_next_run.assert_called_with("mac-a", "worker-a")
                login, run = [entry.args[0] for entry in execute.call_args_list[-2:]]
                self.assertEqual(login[:6], run[:6])
                self.assertEqual(login[-2:], ["login", "--device-auth"])
                self.assertEqual(run[5], "rw" if write_access else "ro")
                self.assertIn("workspace-write" if write_access else "read-only", run)
                self.assertEqual(
                    Path(run[1]), self.repository / ".agent-sandbox" / "worktrees" / task["id"],
                )
                self.assertEqual(self.store.set_claimed_run_state.call_args_list[-2:], [
                    call(self.claim["run_id"], "worker-a", "active"),
                    call(self.claim["run_id"], "worker-a", "finished"),
                ])
        self.assertNotEqual(execute.call_args_list[0].args[0][3], execute.call_args_list[2].args[0][3])

    @patch("agent_control.worker._run_command", return_value=1)
    def test_device_login_failure_does_not_execute_instruction(self, execute) -> None:
        self.assertTrue(self.process())
        execute.assert_called_once()
        self.store.set_claimed_run_state.assert_called_once_with("run-one", "worker-a", "failed")

    @patch("agent_control.worker._run_command", return_value=0)
    def test_phone_connected_worker_does_not_start_device_login_per_task(self, execute):
        credentials = MagicMock()
        home = self.folders.root.parent / "temporary-codex-home"
        credentials.run_home.return_value.__enter__.return_value = home
        connections = {self.project.project_id: credentials}
        self.assertTrue(self.process(project_connections=connections))
        self.store.claim_next_run.assert_called_once_with("mac-a", "worker-a", project_ids=list(connections))
        execute.assert_called_once()
        command = execute.call_args.args[0]
        self.assertIn("exec", command)
        self.assertNotIn("--device-auth", command)
        self.assertEqual(command[command.index("--codex-home") + 1], str(home))
        self.store.set_claimed_run_state.assert_called_with("run-one", "worker-a", "finished")

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    @patch("agent_control.postgres_conversations.PostgresConversationStore.context")
    @patch("agent_control.worker._run_command", return_value=0)
    def test_follow_up_reuses_worktree_with_previous_reply_and_new_permissions(self, execute, context):
        context.return_value = [{"instruction": "Analyse the files", "reply": "The input needs validation."}]
        self.store.run_attachments.return_value = {}
        self.assertTrue(self.process())
        first = execute.call_args.args[0]
        self.claim.update(
            run_id="run-two", instruction="Add the validation", request_scope="owner:message:session-test",
            permissions_snapshot={"worktree_write": True},
        )
        self.assertTrue(self.process())
        follow_up = execute.call_args.args[0]
        self.assertEqual(follow_up[1], first[1])
        self.assertNotEqual(follow_up[3], first[3])
        self.assertEqual(follow_up[5], "rw")
        self.assertIn("The input needs validation.", follow_up[-1])
        self.assertIn("Current user message:\nAdd the validation", follow_up[-1])
        context.assert_called_once_with(self.project.project_id, self.task["id"], "run-two")

    def test_phone_worker_leaves_tasks_queued_without_a_project_connection(self):
        self.assertFalse(self.process(project_connections={}))
        self.store.claim_next_run.assert_not_called()

    @patch("agent_control.worker._run_command", return_value=None)
    def test_canceling_device_sign_in_never_launches_the_agent(self, execute) -> None:
        self.assertTrue(self.process())
        execute.assert_called_once()
        self.assertTrue(callable(execute.call_args.kwargs["cancelled"]))
        self.store.finish_setup_stop.assert_called_once_with("run-one")
        self.store.set_claimed_run_state.assert_not_called()

    @patch("agent_control.worker.os.killpg")
    @patch("agent_control.worker.subprocess.Popen")
    def test_device_login_stops_its_process_group_when_canceled(self, popen, killpg) -> None:
        child = popen.return_value
        child.pid = 123
        child.poll.return_value = None
        self.assertIsNone(_run_command(["login-probe"], cancelled=Mock(side_effect=[False, True])))
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        killpg.assert_called_once_with(123, signal.SIGTERM)
        child.wait.assert_called_once_with(timeout=5)

    @patch("agent_control.worker._run_command", return_value=0)
    @patch("agent_control.worker.run_in_herdr")
    def test_records_the_herdr_terminal_for_the_claimed_run(self, run_in_herdr, execute):
        def finish(_binary, _run_id, _worktree, _command, record):
            record("t13", 100)
            return 0

        run_in_herdr.side_effect = finish
        self.assertTrue(self.process(herdr="/herdr-core"))
        execute.assert_called_once()
        self.store.bind_herdr_terminal.assert_called_once_with("run-one", "worker-a", "t13", 100)
        self.assertEqual(self.store.set_claimed_run_state.call_args_list, [
            call("run-one", "worker-a", "active"), call("run-one", "worker-a", "finished"),
        ])

    @patch("agent_control.worker._run_command", side_effect=[0, 130])
    def test_interrupted_execution_is_not_replayed(self, _execute) -> None:
        self.assertTrue(self.process())
        self.store.set_claimed_run_state.assert_called_with("run-one", "worker-a", "outcome_unknown")

    @patch("agent_control.worker._run_command")
    def test_checkout_outside_approved_folder_is_rejected(self, execute) -> None:
        other = self.repository.parent.parent / "other-project"
        subprocess.run(["git", "init", "-q", "-b", "main", other], check=True)
        outside = self.registry.attach(other)
        task = outside.create("Read the task files", agent="codex")
        self.claim.update(project_id=outside.project_id, task_id=task["id"])
        self.assertTrue(self.process())
        execute.assert_not_called()
        self.store.set_claimed_run_state.assert_called_once_with("run-one", "worker-a", "failed")

    def test_enqueue_has_a_stable_request_key_per_task(self) -> None:
        self.store.latest_task_runs.side_effect = [{}, {self.task["id"]: "run-one"}]
        self.store.enqueue_run.return_value = {"run_id": "run-one", "host_id": "mac-a"}
        self.store.get_run.return_value = self.store.enqueue_run.return_value
        arguments = (self.store, self.registry, self.folders, "mac-a", self.project.project_id, self.task["id"])
        self.assertEqual(enqueue_task(*arguments), enqueue_task(*arguments))
        self.store.enqueue_run.assert_called_once()
        self.assertEqual(self.store.enqueue_run.call_args.kwargs["idempotency_key"], self.task["id"])

    def test_retry_reuses_the_task_and_attachments_and_does_not_duplicate_a_run(self) -> None:
        self.project.plan(self.task["id"])
        failed = {"run_id": "failed-run", "state": "failed", "host_id": "mac-a", "instruction": "Read note"}
        retried = {"run_id": "new-run", "state": "queued", "host_id": "mac-a", "request_scope": "owner:retry:failed-run"}
        self.store.latest_task_runs.side_effect = [{self.task["id"]: key} for key in ("failed-run", "new-run")]
        self.store.get_run.side_effect = [failed, retried]
        self.store.run_attachments.return_value = {"note.txt": b"original"}
        self.store.enqueue_run.return_value = retried
        args = (self.store, self.registry, self.folders, "mac-a", self.project.project_id, self.task["id"], "failed-run")

        self.assertEqual(retry_task_setup(*args), retried)
        self.assertEqual(retry_task_setup(*args), retried)
        self.store.enqueue_run.assert_called_once()
        queued = self.store.enqueue_run.call_args.kwargs
        self.assertEqual(queued["task_id"], self.task["id"])
        self.assertEqual(queued["attachments"], {"note.txt": b"original"})
        self.assertEqual(queued["idempotency_key"], "failed-run")

    @patch("agent_control.worker._run_command")
    def test_web_attachments_are_present_only_during_execution(self, execute) -> None:
        self.claim["request_scope"] = f"owner:submit:{self.project.project_id}"
        self.store.run_attachments.return_value = {"note.txt": b"attachment"}
        mounted = []

        def verify(command, **_options):
            if command[-2:] == ["login", "--device-auth"]:
                self.assertNotIn("--attachments", command)
            else:
                directory = Path(command[command.index("--attachments") + 1])
                self.assertEqual((directory / "note.txt").read_bytes(), b"attachment")
                self.assertIn("/task-attachments", command[-1])
                mounted.append(directory)
            return 0

        execute.side_effect = verify
        self.assertTrue(self.process())
        self.assertEqual(len(mounted), 1)
        self.assertFalse(mounted[0].exists())

    @patch("agent_control.worker._run_command")
    def test_saves_only_the_managed_final_reply(self, execute) -> None:
        def verify(command, **_options):
            if command[-2:] != ["login", "--device-auth"]:
                path = Path(command[command.index("--reply-file") + 1])
                path.write_bytes(b"Read the file.\x00")
            return 0

        execute.side_effect = verify
        self.assertTrue(self.process())
        self.store.set_claimed_run_state.assert_called_with(
            "run-one", "worker-a", "finished", reply="Read the file.\ufffd",
        )
