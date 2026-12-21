"""Build runner invocations and execute agent, sandbox, preview, and cleanup processes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from .paths import project_root
from .progress import run_streaming_agy

MAX_OUTPUT_CHARS = 64_000
SUPPORTED_AGENTS = ("agy", "codex")
MANAGED_AGENT_ADAPTER = "codex"
WORKTREE_WRITE_DEFAULT = False


SandboxExecutor = Callable[[str, list[str]], dict[str, Any]]
AgentExecutor = Callable[[str, str, list[str]], dict[str, Any]]
PreviewExecutor = Callable[[str, int, str], dict[str, Any]]
CleanupExecutor = Callable[[str | None, set[str], bool], dict[str, Any]]


def normalize_agent(agent: str | None = None) -> str:
    chosen = agent if agent is not None else "agy"
    if chosen not in SUPPORTED_AGENTS:
        allowed = ", ".join(SUPPORTED_AGENTS)
        raise ValueError(f"Unsupported agent: {chosen}. Choose one of: {allowed}.")
    return chosen


def build_agent_invocation(
    agent: str, worktree: str, args: list[str] | None = None, *, run: dict[str, Any] | None = None,
    attachment_directory: Path | None = None,
    reply_file: Path | None = None,
    codex_home: Path | None = None,
) -> dict[str, Any]:
    selected = normalize_agent(agent)
    raw_args = list(args or [])
    docker_dir = project_root() / "docker"
    if selected == "agy":
        runner = str(docker_dir / "run-agy.sh")
        runner_args = raw_args[1:] if raw_args[:1] == ["agy"] else raw_args
    else:
        runner = str(docker_dir / "run-codex.sh")
        runner_args = raw_args if raw_args[:1] == ["codex"] else ["codex", *raw_args]
    isolation_args = []
    if run is not None:
        if selected != MANAGED_AGENT_ADAPTER:
            raise ValueError("Isolated runs currently require Codex")
        identity = [run.get(key) for key in ("project_id", "agent_id", "task_id", "run_id")]
        if any(not isinstance(value, str) or not value for value in identity):
            raise ValueError("An isolated run requires project, agent, task and run IDs")
        permissions = run.get("permissions_snapshot")
        if not isinstance(permissions, dict):
            raise ValueError("An isolated run requires a saved permissions snapshot")
        write_access = permissions.get("worktree_write", WORKTREE_WRITE_DEFAULT)
        if type(write_access) is not bool:
            raise ValueError("worktree_write must be a boolean")
        scope = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        isolation_args = ["--run-scope", scope, "--worktree-access", "rw" if write_access else "ro"]
    if attachment_directory is not None:
        if run is None:
            raise ValueError("Attachments require an isolated run.")
        isolation_args.extend(["--attachments", str(attachment_directory)])
    if reply_file is not None:
        if run is None:
            raise ValueError("A reply file requires an isolated run.")
        isolation_args.extend(["--reply-file", str(reply_file)])
    if codex_home is not None:
        if run is None:
            raise ValueError("A temporary Codex home requires an isolated run.")
        isolation_args.extend(["--codex-home", str(codex_home)])
    return {
        "agent": selected,
        "worktree": worktree,
        "runner": runner,
        "args": runner_args,
        "command": [runner, worktree, *isolation_args, "--", *runner_args],
    }


def default_sandbox_executor(
    worktree: str, command: list[str], *, readonly: bool = False, review_snapshot: bool = False
) -> dict[str, Any]:
    runner = project_root() / "docker" / "run-sandbox.sh"
    runner_args = ["--readonly"] if readonly else []
    if review_snapshot:
        runner_args = ["--review-snapshot"]
    completed = subprocess.run(
        ["sh", str(runner), worktree, *runner_args, "--", *command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return {
        "exitCode": completed.returncode,
        "output": (completed.stdout or "")[:MAX_OUTPUT_CHARS],
    }


def default_agent_executor(agent: str, worktree: str, args: list[str] | None = None) -> dict[str, Any]:
    raw_args = list(args or [])
    invocation = build_agent_invocation(agent, worktree, raw_args)
    is_headless_agy = agent == "agy" and any(
        flag in raw_args or any(a.startswith(f"{flag}=") for a in raw_args)
        for flag in ("-p", "--print", "--prompt")
    )
    if is_headless_agy:
        return run_streaming_agy(invocation["command"], worktree)
    if agent == "codex" and raw_args[:1] == ["exec"]:
        print("⏳ Codex is working in an isolated container…", flush=True)
    completed = subprocess.run(["sh", *invocation["command"]], check=False)
    return {"exitCode": completed.returncode}


def _preview_prefix(project_id: str | None) -> str:
    if project_id is None:
        return "agent-preview-task-"
    if not re.fullmatch(r"p-[0-9a-f]{32}", project_id):
        raise ValueError(f"Invalid project ID: {project_id}")
    return f"agent-preview-{project_id}-task-"


def default_preview_executor(
    worktree: str, port: int = 4173, preview_dir: str = "dist", *, project_id: str | None = None
) -> dict[str, Any]:
    print(f"⏳ Switching preview to port {port}…", flush=True)
    runner = project_root() / "docker" / "run-preview.sh"
    env = {**os.environ, "AGENT_PREVIEW_PREFIX": _preview_prefix(project_id)}
    completed = subprocess.run(
        ["sh", str(runner), worktree, str(port), preview_dir],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return {
        "exitCode": completed.returncode,
        "output": (completed.stdout or "").strip(),
    }


def default_cleanup_executor(
    task_id: str | None,
    active_task_ids: set[str],
    stop_codex_proxy: bool,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {"removedContainers": []}

    prefix = _preview_prefix(project_id)
    removed: list[str] = []
    listed = subprocess.run(
        [docker_bin, "ps", "-a", "--filter", f"name=^/?{prefix}", "--format", "{{.Names}}"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode == 0:
        for raw_name in listed.stdout.splitlines():
            name = raw_name.strip()
            if not name.startswith(prefix):
                continue
            owner = "task-" + name.removeprefix(prefix)
            if owner == task_id or owner not in active_task_ids:
                rm_proc = subprocess.run(
                    [docker_bin, "rm", "-f", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if rm_proc.returncode == 0:
                    removed.append(name)

    # Registered projects share the proxy; project cleanup must leave it running.
    if stop_codex_proxy and project_id is None:
        proxy_check = subprocess.run(
            [docker_bin, "ps", "-a", "--filter", "name=^agent-control-openai-proxy$", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        if proxy_check.returncode == 0 and "agent-control-openai-proxy" in proxy_check.stdout.splitlines():
            rm_proxy = subprocess.run(
                [docker_bin, "rm", "-f", "agent-control-openai-proxy"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            if rm_proxy.returncode == 0:
                removed.append("agent-control-openai-proxy")

    return {"removedContainers": removed}
