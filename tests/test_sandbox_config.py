from __future__ import annotations

import importlib.util
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_preview_module():
    spec = importlib.util.spec_from_file_location("preview_server", ROOT / "docker" / "preview_server.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SandboxConfigTests(unittest.TestCase):
    def test_sandbox_runner_keeps_required_runtime_restrictions(self) -> None:
        runner = (ROOT / "docker" / "run-sandbox.sh").read_text(encoding="utf-8")
        for required in (
            "--network none",
            "--read-only",
            "--cap-drop ALL",
            "--security-opt no-new-privileges=true",
            "--pids-limit",
            "--memory",
            "--cpus",
            "--user",
            "--tmpfs /tmp:rw,noexec,nosuid,nodev",
            '--mount "type=bind,source=$worktree,target=/workspace"',
        ):
            self.assertIn(required, runner)
        self.assertNotIn("--privileged", runner)
        self.assertNotIn("docker.sock", runner)

    def test_verification_scripts_use_disposable_repositories_and_python(self) -> None:
        sandbox_script = (ROOT / "docker" / "verify-sandbox.sh").read_text(encoding="utf-8")
        for expected in (
            "mktemp -d",
            'git -C "$demo" init',
            'test "$(id -u)" -ne 0',
            "test ! -e /var/run/docker.sock",
            "Root filesystem was writable",
            "https://example.com",
            "SANDBOX_PROOF.txt",
        ):
            self.assertIn(expected, sandbox_script)

        controller_script = (ROOT / "docker" / "verify-controller.sh").read_text(encoding="utf-8")
        for expected in (
            "mktemp -d",
            'bin/agent-control" repo',
            'bin/agent-control" run task-0001',
            'bin/agent-control" sandbox task-0001 -- python3 --version',
            "worktrees/task-0001",
        ):
            self.assertIn(expected, controller_script)

    def test_codex_runner_uses_internal_network_and_separate_session_volume(self) -> None:
        runner = (ROOT / "docker" / "run-codex.sh").read_text(encoding="utf-8")
        for expected in (
            "docker network create --internal",
            '--network "$network"',
            "source=$volume,target=/home/sandbox/.codex",
            "source=$worktree,target=/workspace",
            "HTTPS_PROXY",
            "--read-only",
            "--cap-drop ALL",
            "OpenAI proxy container failed to start",
        ):
            self.assertIn(expected, runner)
        self.assertNotIn("--privileged", runner)
        self.assertNotIn("docker.sock", runner)

        proxy = (ROOT / "docker" / "codex" / "squid.conf").read_text(encoding="utf-8")
        self.assertIn("pid_filename /tmp/squid.pid", proxy)
        self.assertIn("acl CONNECT method CONNECT", proxy)
        self.assertIn("acl allowed_openai dstdomain .openai.com .chatgpt.com", proxy)
        self.assertIn("http_access deny CONNECT !SSL_ports", proxy)

    def test_antigravity_runner_enforces_sandbox_flags_and_session_settings(self) -> None:
        runner = (ROOT / "docker" / "run-agy.sh").read_text(encoding="utf-8")
        for expected in (
            'git -C "$worktree" rev-parse --is-inside-work-tree',
            'if [ "$branch" = "main" ] || [ "$branch" = "master" ]',
            'data["trustedWorkspaces"] = [worktree]',
            'read_file({worktree}/.env)',
            'write_file({worktree}/.env)',
            "--sandbox",
            '--settings "$session_settings"',
        ):
            self.assertIn(expected, runner)
        self.assertNotIn("--dangerously-skip-permissions", runner)
        self.assertNotIn("docker.sock", runner)

        settings = json.loads((ROOT / "docker" / "agy-sandbox-settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["agentMode"], "auto")
        self.assertTrue(settings["enableTerminalSandbox"])
        self.assertEqual(settings["toolPermission"], "proceed-in-sandbox")
        self.assertFalse(settings["allowNonWorkspaceAccess"])
        for shell_reader in ("command(ls)", "command(cat)", "command(find)", "command(grep)", "command(rg)"):
            self.assertNotIn(shell_reader, settings["permissions"]["allow"])
            self.assertIn(shell_reader, settings["permissions"]["deny"])
        for blocked in (
            "command(git push)",
            "command(git merge)",
            "command(git commit)",
            "command(git -C)",
            "command(docker)",
            "command(cd)",
            "command(regex:\\.\\.)",
        ):
            self.assertIn(blocked, settings["permissions"]["deny"])

    def test_preview_runner_is_read_only_no_egress_and_serves_dist_on_localhost(self) -> None:
        runner = (ROOT / "docker" / "run-preview.sh").read_text(encoding="utf-8")
        for expected in (
            "com.docker.network.bridge.enable_ip_masquerade=false",
            "--dns 127.0.0.1",
            "--read-only",
            "--cap-drop ALL",
            '--publish "127.0.0.1:$port:4173"',
            "source=$worktree/$preview_dir,target=/workspace/dist,readonly",
            "python3 -B /opt/preview_server.py /workspace/dist",
        ):
            self.assertIn(expected, runner)
        self.assertNotIn("--privileged", runner)
        self.assertNotIn("docker.sock", runner)

    def test_preview_server_serves_static_files_and_blocks_path_traversal(self) -> None:
        preview = load_preview_module()
        with tempfile.TemporaryDirectory(prefix="preview-test-") as tmp:
            root = Path(tmp).resolve()
            dist = root / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<h1>Kocia Apteczka</h1>", encoding="utf-8")
            (root / "secret.txt").write_text("do not expose", encoding="utf-8")

            server = preview.create_preview_server(dist, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertIn("Kocia Apteczka", response.read().decode("utf-8"))

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/..%2fsecret.txt", timeout=3)
                self.assertEqual(ctx.exception.code, 404)
                ctx.exception.close()
            finally:
                server.shutdown()
                server.server_close()
