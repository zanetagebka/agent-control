from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .progress import run_streaming_agy

STATE_FILE = "state.json"
RUNS_DIR = "runs"
PROJECT_SANDBOX_DIR = ".agent-sandbox"
WORKTREES_DIR = "worktrees"
MAX_OUTPUT_CHARS = 64_000
SUPPORTED_AGENTS = ("agy", "codex")
ACTIVE_STATUSES = (
    "queued",
    "planned",
    "sandbox_ready",
    "awaiting_approval",
    "sandbox_failed",
    "changes_requested",
)

AGENT_RESPONSE_LANGUAGE = (
    "Communicate in English only, including progress updates and the final summary, "
    "even when the task request is written in another language."
)

SandboxExecutor = Callable[[str, list[str]], dict[str, Any]]
AgentExecutor = Callable[[str, str, list[str]], dict[str, Any]]
PreviewExecutor = Callable[[str, int, str], dict[str, Any]]
CleanupExecutor = Callable[[str | None, set[str], bool], dict[str, Any]]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def format_task_id(sequence: int) -> str:
    return f"task-{sequence:04d}"


def normalize_task_id(task_id: str) -> str:
    raw = task_id.strip()
    if raw.isdigit():
        return format_task_id(int(raw))
    return raw


def ensure_inside(base: Path, *segments: str) -> Path:
    resolved_base = base.resolve()
    target = resolved_base.joinpath(*segments).resolve()
    if target != resolved_base and not target.is_relative_to(resolved_base):
        raise ValueError("Refusing a path outside the controller directory.")
    return target


def normalize_agent(agent: str | None = None) -> str:
    chosen = agent if agent is not None else "agy"
    if chosen not in SUPPORTED_AGENTS:
        allowed = ", ".join(SUPPORTED_AGENTS)
        raise ValueError(f"Unsupported agent: {chosen}. Choose one of: {allowed}.")
    return chosen


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_check_command(worktree: str | Path) -> list[str]:
    wt = Path(worktree)
    if (wt / "package.json").is_file():
        return ["npm", "test"]
    if (wt / "tests").is_dir() or (wt / "pyproject.toml").is_file():
        return ["python3", "-m", "unittest"]
    if (wt / "dist" / "index.html").is_file():
        return [
            "sh",
            "-ceu",
            "test -f dist/index.html && (! test -f dist/app.js || node --check dist/app.js)",
        ]
    return ["python3", "--version"]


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


def run_git(cwd: str | Path, args: list[str]) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Git command failed: git {' '.join(args)}\n{completed.stderr.strip()}")
    return completed.stdout.strip()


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


class Controller:
    def __init__(
        self,
        root: str | Path,
        *,
        execute_sandbox: SandboxExecutor = default_sandbox_executor,
        execute_agent: AgentExecutor = default_agent_executor,
        execute_preview: PreviewExecutor = default_preview_executor,
        execute_cleanup: CleanupExecutor = default_cleanup_executor,
    ) -> None:
        self.root = Path(root).resolve()
        self.state_path = ensure_inside(self.root, STATE_FILE)
        self.execute_sandbox = execute_sandbox
        self.execute_agent = execute_agent
        self.execute_preview = execute_preview
        self.execute_cleanup = execute_cleanup

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        ensure_inside(self.root, RUNS_DIR).mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            self.save(
                {"version": 4, "nextSequence": 1, "repository": None, "activeTaskId": None, "tasks": []}
            )

    def load(self) -> dict[str, Any]:
        self.init()
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, state: dict[str, Any]) -> None:
        self.state_path.write_text(f"{json.dumps(state, indent=2, ensure_ascii=False)}\n", encoding="utf-8")

    def get(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        return self._find_task(state, task_id)

    def list(self) -> list[dict[str, Any]]:
        return self.load()["tasks"]

    @staticmethod
    def detect_project_config(repository: str | Path) -> dict[str, Any]:
        repo = Path(repository).resolve()
        config: dict[str, Any] = {
            "projectType": "unknown",
            "testCommand": None,
            "previewDirectory": None,
            "notes": [],
        }
        package_json = repo / "package.json"
        if package_json.is_file():
            config["projectType"] = "node"
            try:
                scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts", {})
            except (OSError, json.JSONDecodeError):
                scripts = {}
            if isinstance(scripts, dict) and "test" in scripts:
                config["testCommand"] = ["npm", "test"]
            else:
                config["notes"].append("No npm test script was detected; choose a test command manually.")
        elif (repo / "pyproject.toml").is_file() or (repo / "tests").is_dir():
            config.update({"projectType": "python", "testCommand": ["python3", "-m", "unittest"]})
        elif (repo / "Cargo.toml").is_file():
            config.update({"projectType": "rust", "testCommand": ["cargo", "test"]})
        elif (repo / "go.mod").is_file():
            config.update({"projectType": "go", "testCommand": ["go", "test", "./..."]})

        for candidate in ("dist", "build", "out", "public"):
            if (repo / candidate / "index.html").is_file():
                config["previewDirectory"] = candidate
                break
        if config["previewDirectory"] is None:
            config["notes"].append("No static preview directory was detected; preview is disabled until configured.")
        return config

    def setup_project(
        self,
        repository_path: str | Path | None = None,
        *,
        test_command: str | None = None,
        preview_directory: str | None = None,
    ) -> dict[str, Any]:
        if repository_path is not None:
            repository = self.attach_repository(repository_path)
        else:
            repository = self.load().get("repository")
            if not repository:
                raise RuntimeError("Choose a Git repository first: agc setup /absolute/path/to/project")
        config = self.detect_project_config(repository)
        if test_command is not None:
            config["testCommand"] = shlex.split(test_command) if test_command.strip() else None
        if preview_directory is not None:
            clean_dir = preview_directory.strip().strip("/")
            if clean_dir and (Path(clean_dir).is_absolute() or ".." in Path(clean_dir).parts):
                raise ValueError("Preview directory must be a relative path inside the project.")
            config["previewDirectory"] = clean_dir or None
        state = self.load()
        state["projectConfig"] = config
        self.save(state)
        return {"repository": repository, "config": config}

    @staticmethod
    def _configured_check_command(state: dict[str, Any], worktree: str) -> list[str]:
        configured = (state.get("projectConfig") or {}).get("testCommand")
        if isinstance(configured, list) and configured and all(isinstance(arg, str) for arg in configured):
            return configured
        return default_check_command(worktree)

    def _has_configured_preview(self, worktree: str | Path) -> bool:
        preview_dir = str((self.load().get("projectConfig") or {}).get("previewDirectory") or "dist")
        return (Path(worktree) / preview_dir / "index.html").is_file()

    def current_active_task(self) -> dict[str, Any] | None:
        return self._current_active_task(self.load())

    def _current_active_task(self, state: dict[str, Any]) -> dict[str, Any] | None:
        tasks = state.get("tasks", [])
        pinned_id = state.get("activeTaskId")
        if pinned_id:
            for item in tasks:
                if item["id"] == pinned_id and item["status"] in ACTIVE_STATUSES:
                    return item
        return next((t for t in reversed(tasks) if t["status"] in ACTIVE_STATUSES), None)

    def switch_task(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        tid = task["id"]
        if task["status"] not in ACTIVE_STATUSES:
            raise RuntimeError(
                f"Cannot switch to {tid}: task is {task['status']} (its worktree is already closed)."
            )
        if task["status"] == "queued":
            self.plan(tid)
            task = self.run(tid)
            state = self.load()
            task = self._find_task(state, tid)
        elif task["status"] == "planned":
            task = self.run(tid)
            state = self.load()
            task = self._find_task(state, tid)
        state["activeTaskId"] = tid
        task["updatedAt"] = utc_now()
        message = f"Switched active worktree to {tid}."
        task["events"].append({"at": task["updatedAt"], "type": "switched", "message": message})
        self.save(state)
        self.log(task, message)
        return task

    def summarize_tasks(self) -> list[dict[str, Any]]:
        state = self.load()
        repo = state.get("repository")
        tasks = state.get("tasks", [])
        active = self._current_active_task(state)
        active_id = active["id"] if active else None
        summaries: list[dict[str, Any]] = []
        for item in tasks:
            files = self._collect_task_files(item, repo)
            summaries.append(
                {
                    "id": item["id"],
                    "status": item["status"],
                    "agent": item.get("agent", "agy"),
                    "description": item["description"],
                    "changeRequest": item.get("changeRequest"),
                    "files": files["names"],
                    "isActive": item["id"] == active_id,
                }
            )
        return summaries

    def inspect_task(self, task_id: str | None = None) -> dict[str, Any]:
        state = self.load()
        repo = state.get("repository")
        tasks = state.get("tasks", [])
        if task_id:
            task = self._find_task(state, task_id)
        else:
            task = self._current_active_task(state) or (tasks[-1] if tasks else None)
            if task is None:
                raise RuntimeError("No tasks recorded yet.")

        files = self._collect_task_files(task, repo)
        follow_ups: list[str] = []
        for ev in task.get("events", []):
            if ev.get("type") == "changes_requested":
                msg = str(ev.get("message", ""))
                prefix = "Changes requested: "
                follow_ups.append(msg[len(prefix) :] if msg.startswith(prefix) else msg)

        return {
            "task": task,
            "followUps": follow_ups,
            "statusShort": files["status"],
            "stat": files["stat"],
            "files": files["names"],
        }

    def _collect_task_files(self, task: dict[str, Any], repository: str | None) -> dict[str, Any]:
        status_short = ""
        stat = ""
        names: list[str] = []
        wt_str = task.get("worktree")
        base_commit = task.get("baseCommit")
        commit = task.get("commit")

        try:
            if task.get("status") == "merged" and commit and repository and Path(repository).is_dir():
                stat = run_git(repository, ["show", "--stat", "--format=", commit])
                raw_names = run_git(repository, ["show", "--name-only", "--format=", commit])
                names = [line.strip() for line in raw_names.splitlines() if line.strip()]
            elif wt_str and Path(wt_str).is_dir():
                status_short = run_git(wt_str, ["status", "--short"])
                if base_commit:
                    stat = run_git(wt_str, ["diff", "--no-ext-diff", "--stat", base_commit])
                    tracked = run_git(wt_str, ["diff", "--name-only", base_commit]).splitlines()
                else:
                    tracked = []
                seen: list[str] = []
                for name in tracked:
                    clean = name.strip()
                    if clean and clean not in seen:
                        seen.append(clean)
                for line in status_short.splitlines():
                    if len(line) > 3:
                        path_part = line[3:].strip().strip('"')
                        if path_part and path_part not in seen:
                            seen.append(path_part)
                names = seen
        except RuntimeError:
            pass

        if not stat:
            stat = str((task.get("review") or {}).get("stat") or "")
        if not status_short:
            status_short = str((task.get("review") or {}).get("status") or "")
        if not names and status_short:
            for line in status_short.splitlines():
                if len(line) > 3:
                    path_part = line[3:].strip().strip('"')
                    if path_part and path_part not in names:
                        names.append(path_part)
        return {"status": status_short, "stat": stat, "names": names}

    def active_task(self, task_id: str | None = None) -> dict[str, Any]:
        state = self.load()
        if task_id:
            return self._find_task(state, task_id)
        current = self._current_active_task(state)
        if current is not None:
            return current
        raise RuntimeError('No active task. Start one with: agc chat "opis" or agc do "opis"')

    def start_task(self, description: str, *, agent: str | None = None) -> dict[str, Any]:
        created = self.create(description, agent=agent)
        self.plan(created["id"])
        return self.run(created["id"])

    def ensure_worktree_ready(self, task_id: str | None = None) -> dict[str, Any]:
        task = self.active_task(task_id)
        tid = task["id"]
        if task["status"] == "queued":
            self.plan(tid)
            return self.run(tid)
        if task["status"] == "planned":
            return self.run(tid)
        if task["status"] == "changes_requested":
            return self.resume(tid)
        if task["status"] in {"awaiting_approval", "sandbox_failed"}:
            self.request_changes(tid, "Reopened for interactive follow-up.")
            return self.resume(tid)
        return task

    def preview(self, task_id: str | None = None, *, port: int = 4173) -> dict[str, Any]:
        state = self.load()
        if task_id:
            task = self._find_task(state, task_id)
        else:
            current = self._current_active_task(state)
            task = (current if current and current.get("worktree") else None) or next(
                (t for t in reversed(state["tasks"]) if t["status"] in ACTIVE_STATUSES and t.get("worktree")),
                None,
            ) or next((t for t in reversed(state["tasks"]) if t.get("worktree")), None)
            if task is None:
                raise RuntimeError("No task with a worktree available to preview.")
        worktree = task.get("worktree")
        if not worktree:
            raise RuntimeError(f"Run {task['id']} first to create its isolated worktree.")
        preview_dir = str((state.get("projectConfig") or {}).get("previewDirectory") or "dist")
        if not (Path(worktree) / preview_dir / "index.html").is_file():
            raise RuntimeError(
                f"No static preview found in {preview_dir}/. Run agc setup to configure a preview directory, "
                "or use a project-specific preview outside agc."
            )
        result = self.execute_preview(worktree, port, preview_dir)
        exit_code = int(result.get("exitCode", 1))
        output = str(result.get("output", ""))
        if exit_code != 0:
            raise RuntimeError(f"Preview failed for {task['id']}:\n{output}")
        task["updatedAt"] = utc_now()
        message = f"Preview updated on 127.0.0.1:{port}."
        task["events"].append({"at": task["updatedAt"], "type": "previewed", "message": message})
        self.save(state)
        self.log(task, f"{message}\n{output}")
        return {"task": task, "port": port, "output": output}

    def quick_do(
        self,
        instruction: str,
        *,
        agent: str | None = None,
        port: int = 4173,
        start_preview: bool = True,
    ) -> dict[str, Any]:
        running = self._reuse_clean_or_start_task(instruction, agent=agent)
        selected_agent = running["agent"]
        prompt_args = self._headless_prompt_args(selected_agent, instruction, resume_conversation=False)
        launched = self.launch(running["id"], agent=selected_agent, args=prompt_args)
        exit_code = int(launched["lastAgentRun"]["exitCode"])
        if exit_code != 0:
            raise RuntimeError(f"Agent {selected_agent} exited with code {exit_code}.")
        reviewed = self.review(running["id"])
        preview_info = None
        if start_preview and self._has_configured_preview(reviewed["worktree"]):
            preview_info = self.preview(running["id"], port=port)
        return {"task": self.get(running["id"]), "preview": preview_info}

    def _reuse_clean_or_start_task(self, description: str, *, agent: str | None = None) -> dict[str, Any]:
        state = self.load()
        current = self._current_active_task(state)
        candidate = (
            current if current and current["status"] == "sandbox_ready" and current.get("worktree") else None
        )
        if candidate is not None:
            wt = Path(candidate["worktree"])
            if wt.is_dir() and not run_git(wt, ["status", "--porcelain"]).strip():
                if run_git(wt, ["rev-parse", "HEAD"]) == candidate.get("baseCommit"):
                    candidate["description"] = description.strip()
                    if agent is not None:
                        candidate["agent"] = normalize_agent(agent)
                    candidate["updatedAt"] = utc_now()
                    state["activeTaskId"] = candidate["id"]
                    self.save(state)
                    return candidate
        return self.start_task(description, agent=agent)

    def quick_fix(
        self,
        note: str,
        *,
        task_id: str | None = None,
        agent: str | None = None,
        port: int = 4173,
        start_preview: bool = True,
    ) -> dict[str, Any]:
        if not note or not note.strip():
            raise ValueError("Describe the requested change.")
        task = self.active_task(task_id)
        tid = task["id"]
        if task["status"] in {"awaiting_approval", "sandbox_failed"}:
            self.request_changes(tid, note)
            task = self.resume(tid)
        elif task["status"] == "changes_requested":
            task = self.resume(tid)
        elif task["status"] in {"queued", "planned"}:
            task = self.ensure_worktree_ready(tid)

        selected_agent = normalize_agent(agent or task.get("agent"))
        prior_agent = (task.get("lastAgentRun") or {}).get("agent")
        prompt_args = self._headless_prompt_args(
            selected_agent,
            note.strip(),
            resume_conversation=(selected_agent == "agy" and prior_agent == "agy"),
        )
        launched = self.launch(tid, agent=selected_agent, args=prompt_args)
        exit_code = int(launched["lastAgentRun"]["exitCode"])
        if exit_code != 0:
            raise RuntimeError(f"Agent {selected_agent} exited with code {exit_code}.")
        reviewed = self.review(tid)
        preview_info = None
        if start_preview and self._has_configured_preview(reviewed["worktree"]):
            preview_info = self.preview(tid, port=port)
        return {"task": self.get(tid), "preview": preview_info}

    def sync_task(
        self,
        task_id: str | None = None,
        *,
        resolve_with_agent: bool = False,
        agent: str | None = None,
        port: int = 4173,
        start_preview: bool = True,
    ) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id) if task_id else self._current_active_task(state)
        if task is None:
            raise RuntimeError('No active task. Start one with: agc chat "opis" or agc do "opis"')
        tid = task["id"]
        if task["status"] not in ACTIVE_STATUSES:
            raise RuntimeError(f"Cannot sync {tid} while it is {task['status']}.")

        repository = state.get("repository")
        worktree = task.get("worktree")
        branch = task.get("branch")
        old_base = task.get("baseCommit")
        if not repository or not worktree or not branch or not old_base:
            raise RuntimeError(f"Task {tid} does not have an initialized worktree to sync.")

        target_branch = run_git(repository, ["branch", "--show-current"])
        if target_branch != "main":
            raise RuntimeError(f"Refusing to sync: main repository is on {target_branch}, not main.")
        if run_git(repository, ["status", "--porcelain"]).strip():
            raise RuntimeError("Refusing to sync while main worktree has uncommitted changes.")

        new_main = run_git(repository, ["rev-parse", "HEAD"])
        if new_main == old_base:
            return {"task": task, "alreadyUpToDate": True, "usedAgent": False, "preview": None}

        run_git(worktree, ["add", "--all"])
        staged = subprocess.run(
            ["git", "-C", worktree, "diff", "--cached", "--quiet"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        if staged.returncode != 0:
            run_git(worktree, ["commit", "-m", f"Task {tid}: {task['description']}"])

        rebase_proc = subprocess.run(
            ["git", "-C", worktree, "rebase", "main"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        if rebase_proc.returncode == 0:
            task["baseCommit"] = new_main
            if task["status"] in {"awaiting_approval", "sandbox_failed", "changes_requested"}:
                task["status"] = "sandbox_ready"
            task["updatedAt"] = utc_now()
            msg = f"Rebased {branch} onto main ({new_main[:7]})."
            task["events"].append({"at": task["updatedAt"], "type": "rebased", "message": msg})
            self.save(state)
            self.log(task, msg)
            preview_info = None
            if start_preview and self._has_configured_preview(worktree):
                preview_info = self.preview(tid, port=port)
            return {"task": self.get(tid), "alreadyUpToDate": False, "usedAgent": False, "preview": preview_info}

        subprocess.run(
            ["git", "-C", worktree, "rebase", "--abort"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        self.save(state)
        if not resolve_with_agent:
            short_num = int(tid.removeprefix("task-")) if tid.startswith("task-") and tid[5:].isdigit() else tid
            raise RuntimeError(
                f"Automatic rebase of {tid} onto the latest main has conflicts. "
                f"Run: sync {short_num} --resolve (the agent will re-apply changes on the new main), "
                f"review diff/preview, then run: ok {short_num}"
            )

        patch = run_git(worktree, ["diff", "--no-ext-diff", old_base, "HEAD"])
        run_git(worktree, ["reset", "--hard", new_main])
        task["baseCommit"] = new_main
        task["status"] = "sandbox_ready"
        state["activeTaskId"] = tid
        task["updatedAt"] = utc_now()
        reset_msg = f"Reset {branch} to main ({new_main[:7]}) for agent-assisted conflict resolution."
        task["events"].append({"at": task["updatedAt"], "type": "rebase_conflict_reset", "message": reset_msg})
        self.save(state)
        self.log(task, reset_msg)

        selected_agent = normalize_agent(agent or task.get("agent"))
        resolve_prompt = (
            f"Task description: {task['description']}\n\n"
            "Main branch advanced while this task was open and automatic git rebase had conflicts. "
            "This worktree has been reset to the latest main. Re-apply the task's changes cleanly on top of "
            "the current files while preserving the newer features already on main.\n\n"
            f"Original task diff to re-apply:\n```diff\n{patch[:32000]}\n```"
        )
        prompt_args = self._headless_prompt_args(selected_agent, resolve_prompt, resume_conversation=False)
        launched = self.launch(tid, agent=selected_agent, args=prompt_args)
        exit_code = int(launched["lastAgentRun"]["exitCode"])
        if exit_code != 0:
            raise RuntimeError(f"Agent {selected_agent} exited with code {exit_code} while resolving rebase.")
        reviewed = self.review(tid)
        preview_info = None
        if start_preview and self._has_configured_preview(reviewed["worktree"]):
            preview_info = self.preview(tid, port=port)
        return {"task": self.get(tid), "alreadyUpToDate": False, "usedAgent": True, "preview": preview_info}

    def quick_ok(self, task_id: str | None = None) -> dict[str, Any]:
        task = self.active_task(task_id)
        tid = task["id"]
        wt = task.get("worktree")
        if wt and Path(wt).is_dir():
            has_dirty = bool(run_git(wt, ["status", "--porcelain"]).strip())
            has_ahead = bool(task.get("baseCommit") and run_git(wt, ["rev-parse", "HEAD"]) != task["baseCommit"])
            if not has_dirty and not has_ahead:
                raise RuntimeError(
                    f"No changes in {tid} relative to main (the worktree is empty). "
                    f"Use 'fix <description>' to request changes or 'drop {tid}' to close the empty task."
                )
        state = self.load()
        repo = state.get("repository")
        if repo and Path(repo).is_dir() and task.get("baseCommit"):
            current_main = run_git(repo, ["rev-parse", "HEAD"])
            if current_main != task["baseCommit"]:
                print(f"⏳ main advanced — rebasing {tid}…", flush=True)
                synced = self.sync_task(tid, resolve_with_agent=False, start_preview=False)
                task = synced["task"]
        if task["status"] == "changes_requested":
            task = self.resume(tid)
        if task["status"] == "sandbox_ready":
            check_cmd = self._configured_check_command(self.load(), task["worktree"])
            task = self.sandbox(tid, check_cmd)
            if task["status"] != "awaiting_approval":
                output = (task.get("sandbox") or {}).get("output", "")
                raise RuntimeError(f"Offline sandbox check failed for {tid}:\n{output}".strip())
        return self.accept_and_merge(tid)

    def create(self, description: str, *, agent: str | None = None) -> dict[str, Any]:
        if not description or not description.strip():
            raise ValueError("Task description is required.")
        selected_agent = normalize_agent(agent)
        state = self.load()
        task_id = format_task_id(state["nextSequence"])
        state["nextSequence"] += 1
        created_at = utc_now()
        task: dict[str, Any] = {
            "id": task_id,
            "description": description.strip(),
            "agent": selected_agent,
            "status": "queued",
            "createdAt": created_at,
            "updatedAt": created_at,
            "plan": None,
            "simulatedTests": None,
            "worktree": None,
            "events": [
                {
                    "at": created_at,
                    "type": "created",
                    "message": f"Task added to the queue (agent: {selected_agent}).",
                }
            ],
        }
        state["tasks"].append(task)
        self.save(state)
        self.log(task, f"Task created (agent: {selected_agent}).")
        return task

    def set_agent(self, task_id: str, agent: str) -> dict[str, Any]:
        selected_agent = normalize_agent(agent)
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] in {"accepted", "merged", "rejected"}:
            raise RuntimeError(f"Cannot change agent while {task_id} is {task['status']}.")
        task["agent"] = selected_agent
        task["updatedAt"] = utc_now()
        message = f"Agent set to {selected_agent}."
        task["events"].append({"at": task["updatedAt"], "type": "agent_selected", "message": message})
        self.save(state)
        self.log(task, message)
        return task

    def attach_repository(self, repository_path: str | Path) -> str:
        if not repository_path:
            raise ValueError("Repository path is required.")
        repository = run_git(Path(repository_path).resolve(), ["rev-parse", "--show-toplevel"])
        self._prepare_project_sandbox(Path(repository))
        if run_git(repository, ["status", "--porcelain"]).strip():
            raise RuntimeError("Repository must be clean before attaching it to the controller.")
        state = self.load()
        state["repository"] = repository
        self.save(state)
        return repository

    def plan(self, task_id: str) -> dict[str, Any]:
        def work(task: dict[str, Any], _state: dict[str, Any]) -> str:
            task["plan"] = [
                "Inspect the task scope and relevant files.",
                "Make the smallest safe change in the isolated worktree.",
                "Run the project test command and report the result.",
                "Wait for human approval before committing or merging.",
            ]
            return "Planning simulation completed; no external model was called."

        return self._transition(task_id, {"queued"}, "planned", work)

    def run(self, task_id: str) -> dict[str, Any]:
        def work(task: dict[str, Any], state: dict[str, Any]) -> str:
            repository = state.get("repository")
            if not repository:
                raise RuntimeError("Attach a clean Git repository before running a task.")
            sandbox_root = self._project_sandbox_root(Path(repository))
            worktrees_root = ensure_inside(sandbox_root, WORKTREES_DIR)
            worktree = ensure_inside(worktrees_root, task["id"])
            branch = f"agent/{task['id']}"
            run_git(repository, ["worktree", "add", "-b", branch, str(worktree), "HEAD"])
            canonical_worktree = worktree.resolve()
            worktree_root = Path(run_git(canonical_worktree, ["rev-parse", "--show-toplevel"])).resolve()
            if worktree_root != canonical_worktree or not canonical_worktree.is_relative_to(worktrees_root):
                raise RuntimeError("Git created a worktree outside the project sandbox.")
            task["worktree"] = str(canonical_worktree)
            task["branch"] = branch
            task["baseCommit"] = run_git(repository, ["rev-parse", "HEAD"])
            task["sandbox"] = None
            state["activeTaskId"] = task["id"]
            return "Git worktree created on an isolated branch. No source files, commits, or merges were changed."

        return self._transition(task_id, {"planned"}, "sandbox_ready", work)

    def agent_command(
        self,
        task_id: str,
        *,
        agent: str | None = None,
        args: list[str] | None = None,
    ) -> dict[str, Any]:
        task = self.get(task_id)
        if not task.get("worktree"):
            raise RuntimeError(f"Run {task_id} first to create its isolated worktree.")
        selected_agent = normalize_agent(agent or task.get("agent"))
        return build_agent_invocation(selected_agent, task["worktree"], args or [])

    def launch(
        self,
        task_id: str,
        *,
        agent: str | None = None,
        args: list[str] | None = None,
    ) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] != "sandbox_ready":
            raise RuntimeError(f"Cannot launch an agent while {task_id} is {task['status']}.")
        selected_agent = normalize_agent(agent or task.get("agent"))
        extra_args = list(args or [])
        task["agent"] = selected_agent
        started_at = utc_now()
        result = self.execute_agent(selected_agent, task["worktree"], extra_args)
        completed_at = utc_now()
        exit_code = int(result.get("exitCode", 1))
        task["lastAgentRun"] = {
            "agent": selected_agent,
            "args": extra_args,
            "exitCode": exit_code,
            "startedAt": started_at,
            "completedAt": completed_at,
        }
        task["updatedAt"] = completed_at
        event_type = "agent_completed" if exit_code == 0 else "agent_failed"
        message = (
            f"Agent {selected_agent} session finished in {task['worktree']}."
            if exit_code == 0
            else f"Agent {selected_agent} session exited with code {exit_code}."
        )
        task["events"].append({"at": completed_at, "type": event_type, "message": message})
        self.save(state)
        self.log(task, message)
        return task

    def sandbox(self, task_id: str, command: list[str]) -> dict[str, Any]:
        if not command:
            raise ValueError("A sandbox command is required.")
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] != "sandbox_ready":
            raise RuntimeError(f"Cannot run a sandbox command while {task_id} is {task['status']}.")
        started_at = utc_now()
        result = self.execute_sandbox(task["worktree"], list(command))
        completed_at = utc_now()
        exit_code = int(result.get("exitCode", 1))
        output = str(result.get("output", ""))
        task["sandbox"] = {
            "command": list(command),
            "exitCode": exit_code,
            "output": output,
            "startedAt": started_at,
            "completedAt": completed_at,
        }
        task["status"] = "awaiting_approval" if exit_code == 0 else "sandbox_failed"
        task["updatedAt"] = completed_at
        cmd_str = " ".join(command)
        message = (
            f"Sandbox command succeeded: {cmd_str}"
            if exit_code == 0
            else f"Sandbox command failed with exit code {exit_code}: {cmd_str}"
        )
        task["events"].append({"at": completed_at, "type": task["status"], "message": message})
        self.save(state)
        self.log(task, f"{message}\n{output}")
        return task

    def approve(self, task_id: str) -> dict[str, Any]:
        return self._transition(
            task_id,
            {"awaiting_approval"},
            "accepted",
            lambda _t, _s: "Accepted. In this prototype no Git commit or merge is performed.",
        )

    def review(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        worktree = task.get("worktree")
        base_commit = task.get("baseCommit")
        if not worktree or not base_commit:
            raise RuntimeError("Run a task before reviewing it.")
        review = {
            "baseCommit": base_commit,
            "status": run_git(worktree, ["status", "--short"]),
            "stat": run_git(worktree, ["diff", "--no-ext-diff", "--stat", base_commit]),
            "diff": run_git(worktree, ["diff", "--no-ext-diff", "--binary", base_commit]),
        }
        task["review"] = review
        task["updatedAt"] = utc_now()
        task["events"].append(
            {
                "at": task["updatedAt"],
                "type": "reviewed",
                "message": "Review snapshot generated; no files were changed.",
            }
        )
        self.save(state)
        self.log(task, f"Review snapshot generated.\n{review['stat']}")
        return task

    def request_changes(self, task_id: str, note: str) -> dict[str, Any]:
        if not note or not note.strip():
            raise ValueError("Describe the requested change.")

        def work(task: dict[str, Any], _state: dict[str, Any]) -> str:
            task["changeRequest"] = note.strip()
            return f"Changes requested: {task['changeRequest']}"

        return self._transition(task_id, {"awaiting_approval", "sandbox_failed"}, "changes_requested", work)

    def resume(self, task_id: str) -> dict[str, Any]:
        return self._transition(
            task_id,
            {"changes_requested"},
            "sandbox_ready",
            lambda _t, _s: "Task reopened in the same isolated worktree; no files were reset.",
        )

    def accept_and_merge(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] != "awaiting_approval":
            raise RuntimeError(f"Cannot accept and merge {task_id} while it is {task['status']}.")
        repository = state.get("repository")
        worktree = task.get("worktree")
        branch = task.get("branch")
        base_commit = task.get("baseCommit")
        if not repository or not worktree or not branch or not base_commit:
            raise RuntimeError(
                "Task is missing the repository, worktree, branch, or base commit needed for merge."
            )
        target_branch = run_git(repository, ["branch", "--show-current"])
        if target_branch != "main":
            raise RuntimeError(f"Refusing to merge: checked-out branch is {target_branch}, not main.")
        current_main = run_git(repository, ["rev-parse", "HEAD"])
        if current_main != base_commit:
            raise RuntimeError(
                "Refusing to merge: main changed after this task started. Rebase or start a new task."
            )
        if run_git(repository, ["status", "--porcelain"]).strip():
            raise RuntimeError("Refusing to merge into a dirty main worktree.")
        run_git(worktree, ["add", "--all"])
        staged = subprocess.run(
            ["git", "-C", worktree, "diff", "--cached", "--quiet"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        if staged.returncode != 0:
            run_git(worktree, ["commit", "-m", f"Task {task['id']}: {task['description']}"])
        elif run_git(worktree, ["rev-parse", "HEAD"]) == base_commit:
            raise RuntimeError("Refusing to merge: the task has no changes to commit.")
        task["commit"] = run_git(worktree, ["rev-parse", "HEAD"])
        run_git(repository, ["merge", "--ff-only", branch])
        task["status"] = "merged"
        cleanup_info = self._cleanup_task_resources(state, task, force_branch_delete=False)
        task["cleanup"] = cleanup_info
        task["updatedAt"] = utc_now()
        message = (
            f"Accepted and fast-forward merged {branch} into main at {task['commit']}; "
            "worktree, task branch, and preview container cleaned up."
        )
        task["events"].append({"at": task["updatedAt"], "type": "merged", "message": message})
        self.save(state)
        self.log(task, message)
        return task

    def reject(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        allowed = {"queued", "planned", "sandbox_ready", "awaiting_approval", "sandbox_failed", "changes_requested"}
        if task["status"] not in allowed:
            raise RuntimeError(f"Cannot move {task_id} from {task['status']} to rejected.")

        wt_str = task.get("worktree")
        base_commit = task.get("baseCommit")
        if wt_str and Path(wt_str).is_dir() and not task.get("review"):
            try:
                task["review"] = {
                    "baseCommit": base_commit,
                    "status": run_git(wt_str, ["status", "--short"]),
                    "stat": run_git(wt_str, ["diff", "--no-ext-diff", "--stat", base_commit]) if base_commit else "",
                    "diff": run_git(wt_str, ["diff", "--no-ext-diff", "--binary", base_commit]) if base_commit else "",
                }
            except RuntimeError:
                pass

        task["status"] = "rejected"
        cleanup_info = self._cleanup_task_resources(state, task, force_branch_delete=True)
        task["cleanup"] = cleanup_info
        task["updatedAt"] = utc_now()
        message = "Rejected; isolated worktree, task branch, and preview container cleaned up."
        task["events"].append({"at": task["updatedAt"], "type": "rejected", "message": message})
        self.save(state)
        self.log(task, message)
        return task

    def cleanup_finished(self) -> dict[str, Any]:
        state = self.load()
        repository = state.get("repository")
        active_ids = {t["id"] for t in state["tasks"] if t["status"] in ACTIVE_STATUSES}
        if state.get("activeTaskId") and state["activeTaskId"] not in active_ids:
            state["activeTaskId"] = None
        has_active_codex = any(t.get("agent") == "codex" for t in state["tasks"] if t["id"] in active_ids)

        cleaned_worktrees: list[str] = []
        cleaned_branches: list[str] = []
        for entry in state["tasks"]:
            if entry["status"] in ACTIVE_STATUSES:
                continue
            if entry.get("worktree") or entry.get("branch"):
                res = self._cleanup_task_resources(
                    state,
                    entry,
                    force_branch_delete=(entry["status"] == "rejected"),
                    run_docker_cleanup=False,
                )
                if res["worktreeRemoved"]:
                    cleaned_worktrees.append(entry["id"])
                if res["branchRemoved"]:
                    cleaned_branches.append(entry["id"])

        if repository and Path(repository).is_dir():
            worktrees_root = ensure_inside(self._project_sandbox_root(Path(repository)), WORKTREES_DIR)
            if worktrees_root.is_dir():
                for child in sorted(worktrees_root.iterdir()):
                    if child.is_dir() and child.name.startswith("task-") and child.name not in active_ids:
                        if Path.cwd().resolve().is_relative_to(child.resolve()):
                            os.chdir(repository)
                        subprocess.run(
                            ["git", "-C", repository, "worktree", "remove", "--force", str(child)],
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            check=False,
                        )
                        if child.exists():
                            shutil.rmtree(child)
                        if child.name not in cleaned_worktrees:
                            cleaned_worktrees.append(child.name)
                subprocess.run(
                    ["git", "-C", repository, "worktree", "prune"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                )

        docker_res = self.execute_cleanup(None, active_ids, not has_active_codex)
        self.save(state)
        return {
            "cleanedWorktrees": cleaned_worktrees,
            "cleanedBranches": cleaned_branches,
            "removedContainers": docker_res.get("removedContainers", []),
        }

    def _cleanup_task_resources(
        self,
        state: dict[str, Any],
        task: dict[str, Any],
        *,
        force_branch_delete: bool,
        run_docker_cleanup: bool = True,
    ) -> dict[str, Any]:
        active_ids = {
            t["id"] for t in state["tasks"] if t["status"] in ACTIVE_STATUSES and t["id"] != task["id"]
        }
        has_active_codex = any(t.get("agent") == "codex" for t in state["tasks"] if t["id"] in active_ids)
        removed_containers: list[str] = []
        if run_docker_cleanup:
            docker_res = self.execute_cleanup(task["id"], active_ids, not has_active_codex)
            removed_containers = list(docker_res.get("removedContainers", []))

        if state.get("activeTaskId") == task["id"]:
            state["activeTaskId"] = None

        repository = state.get("repository")
        worktree = task.get("worktree")
        branch = task.get("branch")
        worktree_removed = False
        branch_removed = False

        if repository and Path(repository).is_dir():
            repo_path = Path(repository).resolve()
            if worktree:
                worktrees_root = ensure_inside(self._project_sandbox_root(repo_path), WORKTREES_DIR)
                wt_path = ensure_inside(worktrees_root, Path(worktree).name)
                if Path.cwd().resolve().is_relative_to(wt_path):
                    os.chdir(repo_path)
                if wt_path.exists():
                    subprocess.run(
                        ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt_path)],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        check=False,
                    )
                    if wt_path.exists():
                        shutil.rmtree(wt_path)
                    worktree_removed = True
                subprocess.run(
                    ["git", "-C", str(repo_path), "worktree", "prune"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                )
                task["cleanedWorktree"] = str(wt_path)
                task["worktree"] = None

            if branch:
                ref_check = subprocess.run(
                    ["git", "-C", str(repo_path), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                )
                if ref_check.returncode == 0:
                    del_flag = "-D" if force_branch_delete else "-d"
                    del_proc = subprocess.run(
                        ["git", "-C", str(repo_path), "branch", del_flag, branch],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        check=False,
                    )
                    branch_removed = del_proc.returncode == 0

        return {
            "worktreeRemoved": worktree_removed,
            "branchRemoved": branch_removed,
            "removedContainers": removed_containers,
        }

    def log(self, task: dict[str, Any], message: str) -> None:
        log_path = ensure_inside(self.root, RUNS_DIR, f"{task['id']}.log")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{utc_now()} {message}\n")

    @staticmethod
    def agent_prompt(instruction: str) -> str:
        return (
            f"{instruction.strip()}\n\n"
            f"{AGENT_RESPONSE_LANGUAGE}\n"
            "Important: edit files inside this workspace only; do not run git commit, git merge, or git push."
        )

    @staticmethod
    def _headless_prompt_args(agent: str, instruction: str, *, resume_conversation: bool) -> list[str]:
        prompt = Controller.agent_prompt(instruction)
        if agent == "agy":
            return ["--continue", "-p", prompt] if resume_conversation else ["-p", prompt]
        # Codex may write only inside /workspace. The outer Docker runner is
        # still read-only and mounts only this task's isolated worktree. This
        # Codex CLI release already defaults non-interactive `exec` to never
        # ask for approvals; passing the older per-command approval flag is
        # rejected by it.
        return ["exec", "--sandbox", "workspace-write", prompt]

    def _project_sandbox_root(self, repository: Path) -> Path:
        sandbox_root = repository / PROJECT_SANDBOX_DIR
        (sandbox_root / WORKTREES_DIR).mkdir(parents=True, exist_ok=True)
        return sandbox_root.resolve()

    def _prepare_project_sandbox(self, repository: Path) -> None:
        self._project_sandbox_root(repository)
        exclude_path = repository / ".git" / "info" / "exclude"
        ignored_entry = f"{PROJECT_SANDBOX_DIR}/"
        contents = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
        if ignored_entry not in contents.splitlines():
            prefix = "" if not contents or contents.endswith("\n") else "\n"
            with exclude_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{prefix}{ignored_entry}\n")

    def _find_task(self, state: dict[str, Any], task_id: str) -> dict[str, Any]:
        normalized = normalize_task_id(task_id)
        for entry in state["tasks"]:
            if entry["id"] == normalized:
                return entry
        raise KeyError(f"Unknown task: {normalized}")

    def _transition(
        self,
        task_id: str,
        allowed: set[str],
        next_status: str,
        work: Callable[[dict[str, Any], dict[str, Any]], str],
    ) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] not in allowed:
            raise RuntimeError(f"Cannot move {task_id} from {task['status']} to {next_status}.")
        message = work(task, state)
        task["status"] = next_status
        task["updatedAt"] = utc_now()
        task["events"].append({"at": task["updatedAt"], "type": next_status, "message": message})
        self.save(state)
        self.log(task, message)
        return task
