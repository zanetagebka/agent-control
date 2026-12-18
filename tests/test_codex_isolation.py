import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_control.projects import ProjectRegistry


class CodexIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="agc-isolation-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        repository = root / "repo"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repository)], check=True)
        (repository / "README.md").write_text("Codex isolation probe\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
        subprocess.run([
            "git", "-C", str(repository), "-c", "user.name=Isolation Probe",
            "-c", "user.email=probe@example.invalid", "commit", "-qm", "Initial",
        ], check=True)
        self.controller = ProjectRegistry(root / "state").attach(repository)

    def make_run(self, name: str, *, writable: bool):
        task = self.controller.create(name, agent="codex")
        self.controller.plan(task["id"])
        self.controller.run(task["id"])
        return {
            "project_id": self.controller.project_id,
            "task_id": task["id"],
            "agent_id": f"agent-{name}",
            "run_id": f"run-{name}",
            "permissions_snapshot": {"worktree_write": writable},
        }

    def test_scoped_invocation_uses_the_run_snapshot(self) -> None:
        run = self.make_run("probe", writable=False)
        command = self.controller.agent_command(run["task_id"], agent="codex", run=run)["command"]
        self.assertEqual(command[2:3], ["--run-scope"])
        self.assertRegex(command[3], r"^[0-9a-f]{64}$")
        self.assertEqual(command[4:], ["--worktree-access", "ro", "--", "codex"])

        with self.assertRaises(ValueError):
            self.controller.agent_command(
                run["task_id"], agent="codex", run={**run, "project_id": "different-project"}
            )
        with self.assertRaises(ValueError):
            self.controller.agent_command(
                run["task_id"], agent="codex", run={**run, "task_id": "different-task"}
            )

    def test_scoped_runner_connects_proxy_and_selects_a_compatible_mount(self) -> None:
        run = self.make_run("compatibility", writable=False)
        with TemporaryDirectory(prefix="agc-fake-docker-") as directory:
            attachments = Path(directory).resolve() / "attachments"
            attachments.mkdir()
            codex_home = Path(directory).resolve() / "run-home"
            codex_home.mkdir()
            invocation = self.controller.agent_command(
                run["task_id"], agent="codex", run=run,
                attachment_directory=attachments, codex_home=codex_home,
            )["command"]
            docker = Path(directory) / "docker"
            docker.write_text("""#!/bin/sh
case "$1 $2" in
    "version --format") printf '%s\\n' "$DOCKER_TEST_VERSION" ;;
    "network create") echo network-id ;;
    "network connect") printf 'connect %s %s\\n' "$3" "$4" ;;
    "network inspect") echo 172.30.0.2/16 ;;
    "run -d") echo proxy-id ;;
    "inspect --format") echo true ;;
    "run --rm") printf '%s\\n' "$@" ;;
esac
""", encoding="utf-8")
            docker.chmod(0o755)
            for version, mount_option in (("24.0.9", "bind-nonrecursive=true"), ("29.0.0", "bind-recursive=disabled")):
                with self.subTest(version=version):
                    result = subprocess.run(
                        [*invocation, "--version"], capture_output=True, text=True,
                        env={
                            **os.environ,
                            "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
                            "DOCKER_TEST_VERSION": version,
                        },
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"target=/workspace,{mount_option},readonly", result.stdout)
                    self.assertIn(f"source={attachments},target=/task-attachments,readonly,{mount_option}", result.stdout)
                    self.assertIn(f"source={codex_home},target=/agc-codex-home,{mount_option}", result.stdout)
                    self.assertIn("target=/agc-codex-home/sessions,volume-nocopy", result.stdout)
                    self.assertIn("HTTPS_PROXY=http://172.30.0.2:3128", result.stdout)
                    steps = result.stdout.splitlines()
                    self.assertLess(steps.index("connect network-id proxy-id"), steps.index("--init"))

    @unittest.skipUnless(os.environ.get("AGC_TEST_DOCKER") == "1", "Requires access to Docker and the Codex images")
    def test_two_run_sandboxes_have_separate_mounts_and_session_data(self) -> None:
        writable = self.make_run("write", writable=True)
        readonly = self.make_run("read", writable=False)
        attachments = self.controller.root / "probe-attachments"
        attachments.mkdir()
        (attachments / "note.txt").write_text("private task note\n", encoding="utf-8")
        invocations = [
            self.controller.agent_command(
                writable["task_id"], agent="codex", run=writable, attachment_directory=attachments,
            )["command"],
            self.controller.agent_command(readonly["task_id"], agent="codex", run=readonly)["command"],
        ]
        self.assertNotEqual(invocations[0][3], invocations[1][3])

        def verify(index: int) -> None:
            invocation = invocations[index]
            other_worktree = invocations[1 - index][1]
            result = subprocess.run(
                [*invocation[:-1], "sh", "-ceu", """
                    test -f README.md
                    test ! -e "$1"
                    test ! -w .git
                    node -e '
                        const proxy = new URL(process.env.HTTPS_PROXY);
                        const socket = require("node:net").connect(Number(proxy.port), proxy.hostname);
                        socket.on("connect", () => socket.end());
                        socket.setTimeout(3000, () => socket.destroy(new Error("Proxy connection timed out")));
                    '
                    test ! -e "$HOME/.codex/probe"
                    printf '%s' "$2" > "$HOME/.codex/probe"
                    if [ "$2" = 0 ]; then
                        touch write-probe
                        test "$(cat /task-attachments/note.txt)" = "private task note"
                        if touch /task-attachments/write-probe 2>/dev/null; then exit 1; fi
                    elif touch write-probe 2>/dev/null; then
                        exit 1
                    else
                        test ! -e /task-attachments/note.txt
                    fi
                    sleep 2
                    test "$(cat "$HOME/.codex/probe")" = "$2"
                """, "probe", other_worktree, str(index)],
                capture_output=True, text=True, timeout=60, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(verify, (0, 1)))
            self.assertTrue((Path(invocations[0][1]) / "write-probe").exists())
            self.assertFalse((Path(invocations[1][1]) / "write-probe").exists())
        finally:
            for invocation in invocations:
                subprocess.run(
                    ["docker", "volume", "rm", f"agent-codex-run-{invocation[3]}"],
                    capture_output=True, check=False,
                )
