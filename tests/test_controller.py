from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_control.cli import main as cli_main, run_locked_shell, shell_main, tokenize_shell_line
from agent_control.controller import Controller
from agent_control.projects import ProjectRegistry
from agent_control.progress import format_tool_step, inject_stream_json_flag, run_streaming_agy


def run_git(cwd: Path, args: list[str]) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


class ControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdirs: list[tempfile.TemporaryDirectory[str]] = []

    def tearDown(self) -> None:
        for tmp in reversed(self._tempdirs):
            tmp.cleanup()

    def make_tempdir(self, prefix: str) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self._tempdirs.append(tmp)
        return Path(tmp.name).resolve()

    def make_fixture(self, *, sandbox_exit: int = 0) -> tuple[Controller, list[dict[str, object]], list[dict[str, object]]]:
        calls: list[dict[str, object]] = []
        agent_calls: list[dict[str, object]] = []

        def fake_sandbox(worktree: str, command: list[str]) -> dict[str, object]:
            calls.append({"worktree": worktree, "command": command})
            return {"exitCode": sandbox_exit, "output": "sandbox test output"}

        def fake_agent(agent: str, worktree: str, args: list[str]) -> dict[str, object]:
            agent_calls.append({"agent": agent, "worktree": worktree, "args": args})
            return {"exitCode": 0}

        controller = Controller(
            self.make_tempdir("agent-control-"),
            execute_sandbox=fake_sandbox,
            execute_agent=fake_agent,
        )
        return controller, calls, agent_calls

    def make_repository(self) -> Path:
        repo = self.make_tempdir("agent-repo-")
        run_git(repo, ["init", "-b", "main"])
        run_git(repo, ["config", "user.name", "Agent Test"])
        run_git(repo, ["config", "user.email", "agent@example.test"])
        (repo / "README.md").write_text("# Test repository\n", encoding="utf-8")
        run_git(repo, ["add", "README.md"])
        run_git(repo, ["commit", "-m", "Initial commit"])
        return repo

    def test_creates_real_worktree_only_after_planning(self) -> None:
        controller, calls, _ = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)
        created = controller.create("Add a safe hello route")
        self.assertEqual(created["status"], "queued")
        planned = controller.plan(created["id"])
        self.assertEqual(planned["status"], "planned")
        completed = controller.run(created["id"])
        self.assertEqual(completed["status"], "sandbox_ready")
        expected_wt = str((repo / ".agent-sandbox" / "worktrees" / "task-0001").resolve())
        self.assertEqual(completed["worktree"], expected_wt)
        self.assertEqual(run_git(Path(expected_wt), ["rev-parse", "--show-toplevel"]), expected_wt)
        self.assertEqual(run_git(Path(expected_wt), ["status", "--porcelain"]), "")
        self.assertEqual(run_git(repo, ["status", "--porcelain"]), "")
        sandboxed = controller.sandbox(created["id"], ["python3", "--version"])
        self.assertEqual(sandboxed["status"], "awaiting_approval")
        self.assertEqual([call["command"] for call in calls], [["python3", "--version"]])
        self.assertNotEqual(calls[0]["worktree"], expected_wt)
        approved = controller.approve(created["id"])
        self.assertEqual(approved["status"], "accepted")

    def test_archived_worktree_survives_cleanup(self) -> None:
        controller, _, _ = self.make_fixture()
        controller.attach_repository(self.make_repository())
        task = controller.start_task("Keep this worktree")
        worktree = Path(task["worktree"])
        change = worktree / "draft.txt"
        change.write_text("Unsaved work\n", encoding="utf-8")

        controller.archive_task(task["id"])
        self.assertIsNone(controller.current_active_task())
        self.assertEqual(controller.list()[0]["status"], "closed")
        controller.reopen_task(task["id"])
        self.assertEqual(controller.list()[0]["status"], "sandbox_ready")
        controller.archive_task(task["id"], delete=True)
        controller.cleanup_finished()
        self.assertEqual(controller.list(), [])
        self.assertEqual(change.read_text(encoding="utf-8"), "Unsaved work\n")

    def test_task_branch_names_preserve_legacy_and_conflicting_branches(self) -> None:
        controller, _, _ = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)
        run_git(repo, ["branch", "agent/task-0001"])
        first = controller.start_task("Implement toolbar")
        self.assertEqual(first["branch"], "agent/task-implement-toolbar")
        run_git(repo, ["branch", "agent/task-implement-toolbar-0002"])
        second = controller.start_task("Implement toolbar")
        self.assertEqual(second["branch"], "agent/task-implement-toolbar-0002-2")
        self.assertEqual(run_git(repo, ["rev-parse", "agent/task-0001"]), first["baseCommit"])
        self.assertEqual(run_git(Path(first["worktree"]), ["branch", "--show-current"]), first["branch"])

    def test_setup_detects_and_persists_project_test_and_preview_configuration(self) -> None:
        controller, _, _ = self.make_fixture()
        repo = self.make_repository()
        (repo / "package.json").write_text(
            json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8"
        )
        (repo / "build").mkdir()
        (repo / "build" / "index.html").write_text("<h1>Preview</h1>", encoding="utf-8")
        run_git(repo, ["add", "package.json", "build/index.html"])
        run_git(repo, ["commit", "-m", "Add Node build"])

        configured = controller.setup_project(repo)
        self.assertEqual(configured["config"]["projectType"], "node")
        self.assertEqual(configured["config"]["testCommand"], ["npm", "test"])
        self.assertEqual(configured["config"]["previewDirectory"], "build")
        self.assertEqual(controller.load()["projectConfig"]["previewDirectory"], "build")

        overridden = controller.setup_project(test_command="npm run check", preview_directory="site")
        self.assertEqual(overridden["config"]["testCommand"], ["npm", "run", "check"])
        self.assertEqual(overridden["config"]["previewDirectory"], "site")
        with self.assertRaisesRegex(ValueError, "relative path"):
            controller.setup_project(preview_directory="../outside")

    def test_blocks_unplanned_task_from_running(self) -> None:
        controller, _, _ = self.make_fixture()
        controller.attach_repository(self.make_repository())
        created = controller.create("Skip safety gates")
        with self.assertRaisesRegex(RuntimeError, "Cannot move"):
            controller.run(created["id"])

    def test_launch_preserves_a_task_created_by_another_controller(self) -> None:
        controller, _, _ = self.make_fixture()
        controller.attach_repository(self.make_repository())
        first = controller.start_task("First task", agent="codex")
        other = Controller(controller.root)

        def execute_agent(agent: str, worktree: str, args: list[str]) -> dict[str, int]:
            second = other.create("Created while the agent is running")
            self.assertEqual(second["id"], "task-0002")
            return {"exitCode": 0}

        controller.execute_agent = execute_agent
        controller.launch(first["id"])

        self.assertEqual(other.get(first["id"])["events"][-1]["type"], "agent_completed")
        self.assertEqual(other.get("task-0002")["description"], "Created while the agent is running")
        self.assertEqual(other.create("Third task")["id"], "task-0003")

    def test_sandbox_preserves_changes_saved_by_another_controller(self) -> None:
        controller, _, _ = self.make_fixture()
        controller.attach_repository(self.make_repository())
        first = controller.start_task("First task")
        other = Controller(controller.root)

        def execute_sandbox(worktree: str, command: list[str]) -> dict[str, object]:
            other.set_agent(first["id"], "codex")
            other.create("Created while checks are running")
            return {"exitCode": 0, "output": "ok"}

        controller.execute_sandbox = execute_sandbox
        checked = controller.sandbox(first["id"], ["python3", "--version"])

        self.assertEqual(checked["status"], "awaiting_approval")
        self.assertEqual(checked["agent"], "codex")
        self.assertEqual(checked["events"][-2]["type"], "agent_selected")
        self.assertEqual(other.get("task-0002")["description"], "Created while checks are running")

    def test_concurrent_controllers_only_merge_a_task_once(self) -> None:
        controller, _, _ = self.make_fixture()
        controller.execute_cleanup = lambda *_: {"removedContainers": []}
        repo = self.make_repository()
        controller.attach_repository(repo)
        task = controller.start_task("Merge once")
        (Path(task["worktree"]) / "README.md").write_text("# Updated\n", encoding="utf-8")
        controller.sandbox(task["id"], ["python3", "--version"])
        other = Controller(controller.root, execute_cleanup=controller.execute_cleanup)

        def accept(client: Controller) -> str:
            try:
                return client.accept_and_merge(task["id"])["status"]
            except RuntimeError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(accept, (controller, other)))

        self.assertCountEqual(results, ["merged", "Cannot accept and merge task-0001 while it is merged."])
        self.assertEqual(run_git(repo, ["rev-list", "--count", "main"]), "2")
        self.assertEqual(sum(event["type"] == "merged" for event in controller.get(task["id"])["events"]), 1)

    def test_project_registry_preserves_legacy_tasks_and_isolates_matching_ids(self) -> None:
        legacy, _, _ = self.make_fixture()
        repo_a = self.make_repository()
        repo_b = self.make_repository()
        legacy.attach_repository(repo_a)
        first = legacy.start_task("Legacy task in the first project")

        registry = ProjectRegistry(legacy.root)
        project_a = registry.current()
        project_b = registry.attach(repo_b)
        second = project_b.start_task("Task in the second project")

        self.assertNotEqual(project_a.project_id, project_b.project_id)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(project_a.root, legacy.root)
        self.assertEqual(project_a.get(first["id"])["description"], first["description"])
        self.assertEqual(project_b.get(second["id"])["description"], second["description"])
        self.assertNotEqual(first["worktree"], second["worktree"])
        self.assertTrue((project_a.root / "runs" / "task-0001.log").is_file())
        self.assertTrue((project_b.root / "runs" / "task-0001.log").is_file())

        project_a.execute_cleanup = lambda *_: {"removedContainers": []}
        project_a.reject(first["id"])
        self.assertFalse(Path(first["worktree"]).exists())
        self.assertTrue(Path(second["worktree"]).is_dir())
        self.assertEqual(project_b.get(second["id"])["status"], "sandbox_ready")
        reopened = ProjectRegistry(legacy.root)
        self.assertEqual(reopened.current().project_id, project_b.project_id)
        self.assertEqual(reopened.attach(repo_a / ".", select=False).project_id, project_a.project_id)
        self.assertEqual(reopened.current().project_id, project_b.project_id)
        self.assertEqual(reopened.select(project_a.project_id).load()["repository"], str(repo_a))
        with self.assertRaisesRegex(ValueError, "pinned"):
            project_a.attach_repository(repo_b)

    def test_cli_selects_projects_without_moving_tasks_between_repositories(self) -> None:
        root = self.make_tempdir("project-cli-")
        repo_a = self.make_repository()
        repo_b = self.make_repository()

        def agc(*args: str) -> str:
            output = io.StringIO()
            with patch.dict(os.environ, {"AGENT_CONTROL_HOME": str(root)}), redirect_stdout(output):
                self.assertEqual(cli_main(list(args)), 0)
            return output.getvalue()

        agc("repo", str(repo_a))
        first = json.loads(agc("new", "First project task"))
        project_a = ProjectRegistry(root).current().project_id
        agc("setup", str(repo_b))
        second = json.loads(agc("new", "Second project task"))
        self.assertEqual(first["id"], second["id"])
        self.assertIn(f"{project_a} {repo_a}", agc("projects"))
        self.assertEqual(json.loads(agc("list")), [second])
        with patch("sys.stdin", io.StringIO("status\nexit\n")):
            shell_output = agc("shell", "--repo", str(repo_a))
        self.assertIn("First project task", shell_output)
        self.assertNotIn("Second project task", shell_output)
        self.assertEqual(json.loads(agc("list")), [second])
        agc("project", project_a)
        self.assertEqual(json.loads(agc("list")), [first])

    def test_keeps_failed_sandbox_command_out_of_approval(self) -> None:
        controller, _, _ = self.make_fixture(sandbox_exit=23)
        controller.attach_repository(self.make_repository())
        created = controller.create("Run a failing test")
        controller.plan(created["id"])
        controller.run(created["id"])
        failed = controller.sandbox(created["id"], ["python3", "-m", "unittest"])
        self.assertEqual(failed["status"], "sandbox_failed")
        with self.assertRaisesRegex(RuntimeError, "offline checks failed"):
            controller.approve(created["id"])

    def test_reviews_requests_changes_and_fast_forward_merges_accepted_task(self) -> None:
        controller, _, _ = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)
        task = controller.create("Add a cat medicine note")
        controller.plan(task["id"])
        running = controller.run(task["id"])
        wt_readme = Path(running["worktree"]) / "README.md"
        wt_readme.write_text("# Test repository\nadded in the task worktree\n", encoding="utf-8")
        controller.sandbox(task["id"], ["python3", "--version"])
        reviewed = controller.review(task["id"])
        self.assertIn("README.md", reviewed["review"]["stat"])
        self.assertIn("added in the task worktree", reviewed["review"]["diff"])
        changes = controller.request_changes(task["id"], "Use a clearer label.")
        self.assertEqual(changes["status"], "changes_requested")
        resumed = controller.resume(task["id"])
        self.assertEqual(resumed["worktree"], running["worktree"])
        controller.sandbox(task["id"], ["python3", "--version"])
        merged = controller.accept_and_merge(task["id"])
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(run_git(repo, ["branch", "--show-current"]), "main")
        self.assertEqual(run_git(repo, ["log", "-1", "--format=%s"]), "Task task-0001: Add a cat medicine note")
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Test repository\nadded in the task worktree\n")

    def test_refuses_merge_when_main_advanced(self) -> None:
        controller, _, _ = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)
        task = controller.create("Change a label")
        controller.plan(task["id"])
        running = controller.run(task["id"])
        (Path(running["worktree"]) / "task.txt").write_text("task change\n", encoding="utf-8")
        controller.sandbox(task["id"], ["python3", "--version"])
        (repo / "main.txt").write_text("main change\n", encoding="utf-8")
        run_git(repo, ["add", "main.txt"])
        run_git(repo, ["commit", "-m", "Main changed"])
        with self.assertRaisesRegex(RuntimeError, "main changed"):
            controller.accept_and_merge(task["id"])

    def test_supports_selecting_and_launching_both_agy_and_codex(self) -> None:
        controller, _, agent_calls = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)
        task = controller.create("Build checklist filter", agent="agy")
        self.assertEqual(task["agent"], "agy")
        with self.assertRaisesRegex(ValueError, "Unsupported agent"):
            controller.create("Bad agent", agent="unknown")
        with self.assertRaisesRegex(RuntimeError, "while task-0001 is queued"):
            controller.launch(task["id"])

        controller.plan(task["id"])
        running = controller.run(task["id"])

        agy_cmd = controller.agent_command(task["id"])
        self.assertEqual(agy_cmd["agent"], "agy")
        self.assertTrue(agy_cmd["runner"].endswith("run-agy.sh"))
        self.assertEqual(agy_cmd["args"], [])

        controller.launch(task["id"], args=["-p", "Inspect README"])
        controller.set_agent(task["id"], "codex")
        codex_cmd = controller.agent_command(task["id"], args=["exec", "check layout"])
        self.assertEqual(codex_cmd["agent"], "codex")
        self.assertTrue(codex_cmd["runner"].endswith("run-codex.sh"))
        self.assertEqual(codex_cmd["args"], ["codex", "exec", "check layout"])

        after_codex = controller.launch(task["id"], args=["exec", "check layout"])
        self.assertEqual(after_codex["status"], "sandbox_ready")
        self.assertEqual(after_codex["lastAgentRun"]["agent"], "codex")
        self.assertEqual(
            agent_calls,
            [
                {"agent": "agy", "worktree": running["worktree"], "args": ["-p", "Inspect README"]},
                {"agent": "codex", "worktree": running["worktree"], "args": ["exec", "check layout"]},
            ],
        )
        with self.assertRaisesRegex(RuntimeError, "while it is sandbox_ready"):
            controller.accept_and_merge(task["id"])

    def test_preserves_legacy_v3_state_and_cli_commands(self) -> None:
        state_dir = self.make_tempdir("legacy-state-")
        repo = self.make_repository()
        legacy = {
            "version": 3,
            "nextSequence": 3,
            "repository": str(repo),
            "tasks": [
                {
                    "id": "task-0001",
                    "description": "Legacy task without agent field",
                    "status": "accepted",
                    "createdAt": "2026-11-23T16:34:46.058Z",
                    "updatedAt": "2026-11-23T16:38:09.269Z",
                    "plan": [],
                    "simulatedTests": None,
                    "worktree": None,
                    "events": [],
                }
            ],
        }
        (state_dir / "state.json").write_text(json.dumps(legacy), encoding="utf-8")

        buf = io.StringIO()
        with patch.dict(os.environ, {"AGENT_CONTROL_HOME": str(state_dir)}), redirect_stdout(buf):
            rc = cli_main(["new", "--agent", "codex", "Add evening dose toggle"])
        self.assertEqual(rc, 0)
        created = json.loads(buf.getvalue())
        self.assertEqual(created["id"], "task-0003")
        self.assertEqual(created["agent"], "codex")
        tasks = Controller(state_dir).list()
        self.assertEqual([t["id"] for t in tasks], ["task-0001", "task-0003"])

    def test_phone_shortcuts_quick_do_fix_preview_and_ok_end_to_end(self) -> None:
        sandbox_calls: list[list[str]] = []
        agent_calls: list[tuple[str, list[str]]] = []
        preview_calls: list[tuple[str, int, str]] = []

        def fake_sandbox(_worktree: str, command: list[str]) -> dict[str, object]:
            sandbox_calls.append(command)
            return {"exitCode": 0, "output": "syntax ok"}

        def fake_agent(agent: str, worktree: str, args: list[str]) -> dict[str, object]:
            agent_calls.append((agent, args))
            dist = Path(worktree) / "dist"
            dist.mkdir(exist_ok=True)
            (dist / "index.html").write_text("<h1>Kocia</h1>\n", encoding="utf-8")
            (dist / "app.js").write_text(f"// {args[-1].splitlines()[0]}\n", encoding="utf-8")
            return {"exitCode": 0}

        def fake_preview(worktree: str, port: int, preview_dir: str) -> dict[str, object]:
            preview_calls.append((worktree, port, preview_dir))
            return {"exitCode": 0, "output": f"Preview: http://127.0.0.1:{port}"}

        controller = Controller(
            self.make_tempdir("phone-shortcuts-"),
            execute_sandbox=fake_sandbox,
            execute_agent=fake_agent,
            execute_preview=fake_preview,
        )
        repo = self.make_repository()
        controller.setup_project(
            repo,
            test_command="sh -ceu 'test -f dist/index.html && node --check dist/app.js'",
        )

        first = controller.quick_do("Add reset button", port=4173)
        wt = first["task"]["worktree"]
        self.assertEqual(first["task"]["id"], "task-0001")
        self.assertEqual(preview_calls, [(wt, 4173, "dist")])
        self.assertEqual(agent_calls[0][0], "agy")
        self.assertEqual(agent_calls[0][1][0], "-p")

        self.assertEqual(
            Controller._headless_prompt_args("codex", "Improve visual styles", resume_conversation=False)[:3],
            ["exec", "--sandbox", "workspace-write"],
        )

        second = controller.quick_fix("Make button smaller", port=4173)
        self.assertEqual(second["task"]["worktree"], wt)
        self.assertEqual(agent_calls[1][1][:2], ["--continue", "-p"])
        self.assertEqual(len(preview_calls), 2)

        merged = controller.quick_ok()
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(len(sandbox_calls), 1)
        self.assertIn("node --check dist/app.js", " ".join(sandbox_calls[0]))
        self.assertIn("Make button smaller", (repo / "dist" / "app.js").read_text(encoding="utf-8"))

    def test_streaming_progress_formats_live_tool_steps_and_result(self) -> None:
        wt = self.make_tempdir("progress-wt-")
        cmd = inject_stream_json_flag(["/path/run-agy.sh", str(wt), "--", "-p", "hi"])
        self.assertEqual(cmd, ["/path/run-agy.sh", str(wt), "--", "--output-format", "stream-json", "-p", "hi"])

        step_line = format_tool_step(
            wt,
            {
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {"parameters": {"Path": str(wt / "dist" / "app.js")}},
            },
        )
        self.assertEqual(step_line, "✏️  Editing dist/app.js")

        fake_runner = wt / "fake-stream.sh"
        fake_runner.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' \'{{"event":"step_update","step_update":{{"state":"ACTIVE","step_type":"tool","tool_name":"read_file","tool_info":{{"parameters":{{"Path":"{wt}/dist/index.html"}}}}}}}}\'\n'
            'printf \'%s\\n\' \'{"event":"result","result":{"status":"SUCCESS","duration_seconds":2.3,"response":"Zrobione!"}}\'\n',
            encoding="utf-8",
        )
        out = io.StringIO()
        res = run_streaming_agy([str(fake_runner), str(wt), "--", "-p", "test"], wt, out=out)
        self.assertEqual(res["exitCode"], 0)
        rendered = out.getvalue()
        self.assertIn("⏳ Antigravity is working in the sandbox…", rendered)
        self.assertIn("🔎 Reading dist/index.html", rendered)
        self.assertIn("✓ Agent finished (2.3s)", rendered)
        self.assertIn("Zrobione!", rendered)

    def test_locked_agc_shell_blocks_directory_escapes_and_runs_allowed_workflow(self) -> None:
        self.assertEqual(tokenize_shell_line("agc do zmien kolor"), ["do", "zmien", "kolor"])
        self.assertEqual(tokenize_shell_line("do don't hide header"), ["do", "don't", "hide", "header"])

        agent_calls: list[tuple[str, list[str]]] = []

        def fake_sandbox(_worktree: str, _command: list[str]) -> dict[str, object]:
            return {"exitCode": 0, "output": "ok"}

        def fake_agent(agent: str, worktree: str, args: list[str]) -> dict[str, object]:
            agent_calls.append((agent, args))
            (Path(worktree) / "README.md").write_text("# Updated in locked shell\n", encoding="utf-8")
            return {"exitCode": 0}

        controller = Controller(
            self.make_tempdir("locked-shell-"),
            execute_sandbox=fake_sandbox,
            execute_agent=fake_agent,
        )
        repo = self.make_repository()
        other_repo = self.make_repository()

        with self.assertRaisesRegex(RuntimeError, "No repository attached"):
            run_locked_shell(controller, stdin=io.StringIO("exit\n"), stdout=io.StringIO())

        script = "\n".join(
            [
                "cd ..",
                "ls ..",
                "/bin/zsh",
                f"repo {other_repo}",
                "sandbox task-0001 -- uname -a",
                "chat -- --no-sandbox",
                "pwd",
                "do --no-preview add note",
                "agent",
                "agent codex",
                "agent unknown",
                "agc status",
                "ok",
                "exit",
                "",
            ]
        )
        out = io.StringIO()
        rc = run_locked_shell(controller, repo=str(repo), stdin=io.StringIO(script), stdout=out)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn(f"locked project: {repo}", text)
        self.assertIn("Blocked in agc shell: 'cd'", text)
        self.assertIn("Blocked in agc shell: 'ls'", text)
        self.assertIn("Blocked in agc shell: '/bin/zsh'", text)
        self.assertIn("Blocked in agc shell: 'repo'", text)
        self.assertIn("Passing raw '--' flags is blocked", text)
        self.assertIn("Locked folder: " + str(repo), text)
        self.assertIn("Agent for task-0001: agy", text)
        self.assertIn("Agent for task-0001 set to: codex", text)
        self.assertIn("Unsupported agent", text)
        self.assertIn("Merged the reviewed changes into main", text)
        self.assertEqual(controller.load()["repository"], str(repo))
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Updated in locked shell\n")

        keep_out = io.StringIO()
        with patch.dict(os.environ, {"AGENT_CONTROL_HOME": str(controller.root)}):
            rc_login = shell_main(["-l", "--keep-open"]) if False else run_locked_shell(
                controller,
                keep_open=True,
                stdin=io.StringIO("exit\nstatus\n"),
                stdout=keep_out,
            )
            with redirect_stdout(keep_out):
                with patch("sys.stdin", io.StringIO("pwd\nexit\n")):
                    rc_entry = shell_main(["-l"])
        self.assertEqual(rc_login, 0)
        self.assertEqual(rc_entry, 0)
        self.assertIn("--keep-open is active", keep_out.getvalue())

    def test_tasks_and_show_commands_support_numeric_ids_and_chat_file_hints(self) -> None:
        controller, _, _ = self.make_fixture()
        repo = self.make_repository()
        controller.attach_repository(repo)

        first = controller.start_task("Dodaj widok wieczorny")
        (Path(first["worktree"]) / "README.md").write_text("# Wieczór\n", encoding="utf-8")
        controller.sandbox(first["id"], ["python3", "--version"])
        controller.request_changes(first["id"], "Popraw kontrast nagłówka")
        controller.resume(first["id"])
        controller.sandbox(first["id"], ["python3", "--version"])
        controller.accept_and_merge(first["id"])

        second = controller.start_task("Interactive chat session")
        (Path(second["worktree"]) / "notes.txt").write_text("notatka\n", encoding="utf-8")

        out = io.StringIO()
        rc = run_locked_shell(
            controller,
            stdin=io.StringIO("tasks\nshow 1\nshow 2\nexit\n"),
            stdout=out,
        )
        self.assertEqual(rc, 0)
        rendered = out.getvalue()
        self.assertIn("Tasks (2):", rendered)
        self.assertIn("task-0001 [merged] (agy) — Dodaj widok wieczorny", rendered)
        self.assertIn("* task-0002 [sandbox_ready] (agy) — Interactive chat session [notes.txt]", rendered)
        self.assertIn("Popraw kontrast nagłówka", rendered)
        self.assertIn("README.md", rendered)
        self.assertIn("notes.txt", rendered)

    def test_merge_drop_and_clean_automatically_remove_worktree_branch_and_docker_containers(self) -> None:
        cleanup_calls: list[tuple[str | None, set[str], bool]] = []

        def fake_sandbox(_worktree: str, _command: list[str]) -> dict[str, object]:
            return {"exitCode": 0, "output": "ok"}

        def fake_cleanup(task_id: str | None, active_ids: set[str], stop_proxy: bool) -> dict[str, object]:
            cleanup_calls.append((task_id, set(active_ids), stop_proxy))
            removed = [f"agent-preview-{task_id}"] if task_id else ["agent-preview-stale"]
            return {"removedContainers": removed}

        controller = Controller(
            self.make_tempdir("auto-cleanup-"),
            execute_sandbox=fake_sandbox,
            execute_cleanup=fake_cleanup,
        )
        repo = self.make_repository()
        controller.attach_repository(repo)

        merged_task = controller.start_task("Merge and clean up")
        wt1 = Path(merged_task["worktree"])
        (wt1 / "README.md").write_text("# Merged cleanly\n", encoding="utf-8")
        merged = controller.quick_ok(merged_task["id"])
        self.assertEqual(merged["status"], "merged")
        self.assertIsNone(merged["worktree"])
        self.assertFalse(wt1.exists())
        branches_after_merge = run_git(repo, ["branch", "--list", "agent/*"])
        self.assertEqual(branches_after_merge, "")
        self.assertEqual(cleanup_calls[0], ("task-0001", set(), True))

        dropped_task = controller.start_task("Discard experiment", agent="codex")
        wt2 = Path(dropped_task["worktree"])
        (wt2 / "scratch.txt").write_text("temp\n", encoding="utf-8")
        dropped = controller.reject(dropped_task["id"])
        self.assertEqual(dropped["status"], "rejected")
        self.assertIsNone(dropped["worktree"])
        self.assertFalse(wt2.exists())
        self.assertEqual(run_git(repo, ["branch", "--list", "agent/*"]), "")
        self.assertEqual(cleanup_calls[1], ("task-0002", set(), True))
        # History / touched files remain inspectable even after worktree removal:
        inspected = controller.inspect_task("2")
        self.assertIn("scratch.txt", inspected["files"])

        orphan = repo / ".agent-sandbox" / "worktrees" / "task-0099"
        orphan.mkdir(parents=True)
        (orphan / "leftover.txt").write_text("old\n", encoding="utf-8")
        swept = controller.cleanup_finished()
        self.assertFalse(orphan.exists())
        self.assertIn("task-0099", swept["cleanedWorktrees"])

    def test_switch_and_use_commands_change_active_worktree_for_fix_diff_and_prompt(self) -> None:
        agent_calls: list[tuple[str, str, list[str]]] = []

        def fake_sandbox(_worktree: str, _command: list[str]) -> dict[str, object]:
            return {"exitCode": 0, "output": "ok"}

        def fake_agent(agent: str, worktree: str, args: list[str]) -> dict[str, object]:
            agent_calls.append((agent, worktree, args))
            (Path(worktree) / "step.txt").write_text(f"{args}\n", encoding="utf-8")
            return {"exitCode": 0}

        controller = Controller(
            self.make_tempdir("switch-wt-"),
            execute_sandbox=fake_sandbox,
            execute_agent=fake_agent,
        )
        repo = self.make_repository()
        controller.attach_repository(repo)

        t1 = controller.start_task("Pierwszy temat")
        t2 = controller.start_task("Drugi temat")
        self.assertEqual(controller.active_task()["id"], "task-0002")

        out = io.StringIO()
        rc = run_locked_shell(
            controller,
            stdin=io.StringIO("switch\nswitch 1\nfix --no-preview dopracuj pierwszy\nuse 2\nstatus\nexit\n"),
            stdout=out,
        )
        self.assertEqual(rc, 0)
        rendered = out.getvalue()
        self.assertIn("Open tasks", rendered)
        self.assertIn("✓ Active worktree: task-0001", rendered)
        self.assertEqual(agent_calls[0][1], t1["worktree"])
        self.assertIn("✓ Active worktree: task-0002", rendered)
        self.assertEqual(controller.active_task()["id"], t2["id"])

        controller.quick_ok("1")
        with self.assertRaisesRegex(RuntimeError, "already closed"):
            controller.switch_task("1")

    def test_quick_ok_rejects_empty_worktree_early_and_merges_precommitted_branch(self) -> None:
        sandbox_calls: list[list[str]] = []

        def fake_sandbox(_wt: str, cmd: list[str]) -> dict[str, object]:
            sandbox_calls.append(cmd)
            return {"exitCode": 0, "output": "ok"}

        controller = Controller(self.make_tempdir("empty-or-precommit-"), execute_sandbox=fake_sandbox)
        repo = self.make_repository()
        controller.attach_repository(repo)

        empty_task = controller.start_task("Puste zadanie")
        with self.assertRaisesRegex(RuntimeError, "No changes in task-0001"):
            controller.quick_ok(empty_task["id"])
        self.assertEqual(sandbox_calls, [])
        controller.reject(empty_task["id"])

        precommitted = controller.start_task("Już zacommitowane w worktree")
        wt = Path(precommitted["worktree"])
        (wt / "feature.txt").write_text("gotowe\n", encoding="utf-8")
        run_git(wt, ["add", "feature.txt"])
        run_git(wt, ["commit", "-m", "Manual commit in worktree"])
        merged = controller.quick_ok(precommitted["id"])
        self.assertEqual(merged["status"], "merged")
        self.assertEqual((repo / "feature.txt").read_text(encoding="utf-8"), "gotowe\n")

    def test_quick_ok_auto_rebases_cleanly_and_sync_resolve_handles_conflicts(self) -> None:
        agent_calls: list[tuple[str, list[str]]] = []

        def fake_sandbox(_wt: str, _cmd: list[str]) -> dict[str, object]:
            return {"exitCode": 0, "output": "ok"}

        def fake_agent(agent: str, worktree: str, args: list[str]) -> dict[str, object]:
            agent_calls.append((agent, args))
            (Path(worktree) / "README.md").write_text("# Combined main + task2\n", encoding="utf-8")
            return {"exitCode": 0}

        controller = Controller(
            self.make_tempdir("rebase-flow-"),
            execute_sandbox=fake_sandbox,
            execute_agent=fake_agent,
        )
        repo = self.make_repository()
        controller.attach_repository(repo)

        # Two parallel tasks touching different files -> quick_ok auto-rebases second task cleanly!
        t1 = controller.start_task("Add first.txt")
        t2 = controller.start_task("Add second.txt")
        (Path(t1["worktree"]) / "first.txt").write_text("one\n", encoding="utf-8")
        (Path(t2["worktree"]) / "second.txt").write_text("two\n", encoding="utf-8")

        controller.quick_ok(t1["id"])
        merged2 = controller.quick_ok(t2["id"])
        self.assertEqual(merged2["status"], "merged")
        self.assertEqual((repo / "first.txt").read_text(encoding="utf-8"), "one\n")
        self.assertEqual((repo / "second.txt").read_text(encoding="utf-8"), "two\n")

        # Two parallel tasks touching the exact same line -> conflict -> sync --resolve via agent!
        t3 = controller.start_task("Edit README in t3")
        t4 = controller.start_task("Edit README in t4")
        (Path(t3["worktree"]) / "README.md").write_text("# From t3\n", encoding="utf-8")
        (Path(t4["worktree"]) / "README.md").write_text("# From t4\n", encoding="utf-8")

        controller.quick_ok(t3["id"])
        with self.assertRaisesRegex(RuntimeError, "sync 4 --resolve"):
            controller.quick_ok(t4["id"])

        resolved = controller.sync_task("4", resolve_with_agent=True, start_preview=False)
        self.assertTrue(resolved["usedAgent"])
        self.assertIn("From t4", agent_calls[0][1][-1])
        merged4 = controller.quick_ok("4")
        self.assertEqual(merged4["status"], "merged")
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Combined main + task2\n")
