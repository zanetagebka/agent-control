"""Build runner invocations and execute agent, sandbox, preview, and cleanup processes."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable

from .paths import project_root
from .progress import run_streaming_agy

MAX_OUTPUT_CHARS = 64_000
SUPPORTED_AGENTS = ("agy", "codex")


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


def build_agent_invocation(agent: str, worktree: str, args: list[str] | None = None) -> dict[str, Any]:
    selected = normalize_agent(agent)
    raw_args = list(args or [])
    docker_dir = project_root() / "docker"
    if selected == "agy":
        runner = str(docker_dir / "run-agy.sh")
        runner_args = raw_args[1:] if raw_args[:1] == ["agy"] else raw_args
    else:
        runner = str(docker_dir / "run-codex.sh")
        runner_args = raw_args if raw_args[:1] == ["codex"] else ["codex", *raw_args]
    return {
        "agent": selected,
        "worktree": worktree,
        "runner": runner,
        "args": runner_args,
        "command": [runner, worktree, "--", *runner_args],
    }


def default_sandbox_executor(worktree: str, command: list[str]) -> dict[str, Any]:
    runner = project_root() / "docker" / "run-sandbox.sh"
    completed = subprocess.run(
        ["sh", str(runner), worktree, "--", *command],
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


def default_preview_executor(worktree: str, port: int = 4173, preview_dir: str = "dist") -> dict[str, Any]:
    print(f"⏳ Switching preview to port {port}…", flush=True)
    runner = project_root() / "docker" / "run-preview.sh"
    completed = subprocess.run(
        ["sh", str(runner), worktree, str(port), preview_dir],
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
) -> dict[str, Any]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {"removedContainers": []}

    removed: list[str] = []
    listed = subprocess.run(
        [docker_bin, "ps", "-a", "--filter", "name=^agent-preview-", "--format", "{{.Names}}"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode == 0:
        for raw_name in listed.stdout.splitlines():
            name = raw_name.strip()
            if not name:
                continue
            owner = name.removeprefix("agent-preview-")
            if (task_id and name == f"agent-preview-{task_id}") or owner not in active_task_ids:
                rm_proc = subprocess.run(
                    [docker_bin, "rm", "-f", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if rm_proc.returncode == 0:
                    removed.append(name)

    if stop_codex_proxy:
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
