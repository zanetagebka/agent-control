"""Coordinate task transitions, Git worktrees, and runner results."""

from __future__ import annotations

import shlex
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial, wraps
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .project_config import detect_project_config
from .review import (
    capture_frozen_workspace_review,
    capture_worktree_review,
    checks_config_version,
    evaluate_review_snapshot,
    materialize_review_workspace,
    normalize_checks_config,
    resolve_configured_checks,
    review_merge_tree,
    worktree_review_fingerprint,
)
from .runners import (
    MAX_OUTPUT_CHARS,
    SUPPORTED_AGENTS,
    AgentExecutor,
    CleanupExecutor,
    PreviewExecutor,
    SandboxExecutor,
    build_agent_invocation,
    default_agent_executor,
    default_cleanup_executor,
    default_preview_executor,
    default_sandbox_executor,
    normalize_agent,
)
from .state_store import StateStore
from .worktrees import (
    belongs_to_project,
    commit_if_dirty,
    create_task_worktree,
    delete_task_branch,
    merge_reviewed_tree,
    prepare_project_sandbox,
    rebase_onto_main,
    remove_orphan_worktrees,
    remove_task_worktree,
    review_snapshot,
    run_git,
)

ACTIVE_STATUSES = (
    "queued",
    "planned",
    "sandbox_ready",
    "awaiting_approval",
    "sandbox_failed",
    "changes_requested",
)
REVIEWABLE_STATUSES = {"sandbox_ready", "awaiting_approval", "sandbox_failed"}
ARCHIVED_STATUSES = ("closed", "deleted")

AGENT_RESPONSE_LANGUAGE = (
    "Communicate in English only, including progress updates and the final summary, "
    "even when the task request is written in another language."
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def format_task_id(sequence: int) -> str:
    return f"task-{sequence:04d}"


def normalize_task_id(task_id: str) -> str:
    raw = task_id.strip()
    if raw.isdigit():
        return format_task_id(int(raw))
    return raw


def _serialize_state(method: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(method)
    def locked(controller: Controller, *args: Any, **kwargs: Any) -> Any:
        with controller._state_store.locked():
            return method(controller, *args, **kwargs)

    return locked


class Controller:
    def __init__(
        self,
        root: str | Path,
        *,
        project_id: str | None = None,
        repository: str | None = None,
        execute_sandbox: SandboxExecutor = default_sandbox_executor,
        execute_agent: AgentExecutor = default_agent_executor,
        execute_preview: PreviewExecutor = default_preview_executor,
        execute_cleanup: CleanupExecutor = default_cleanup_executor,
    ) -> None:
        self._state_store = StateStore(root)
        self.root = self._state_store.root
        self.state_path = self._state_store.state_path
        self.state_lock_path = self._state_store.state_lock_path
        self.project_id = project_id
        self._repository = repository
        self.execute_sandbox = execute_sandbox
        self.execute_agent = execute_agent
        self.execute_preview = (
            partial(default_preview_executor, project_id=project_id)
            if project_id and execute_preview is default_preview_executor else execute_preview
        )
        self.execute_cleanup = (
            partial(default_cleanup_executor, project_id=project_id)
            if project_id and execute_cleanup is default_cleanup_executor else execute_cleanup
        )

    def init(self) -> None:
        self._state_store.init()

    def load(self) -> dict[str, Any]:
        state = self._state_store.load()
        if self._repository is not None and state.get("repository") != self._repository:
            raise RuntimeError(f"Project {self.project_id} state does not match its registered repository.")
        return state

    def save(self, state: dict[str, Any]) -> None:
        self._state_store.save(state)

    detect_project_config = staticmethod(detect_project_config)

    def get(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        return self._find_task(state, task_id)

    def list(self) -> list[dict[str, Any]]:
        return [task for task in self.load()["tasks"] if task["status"] != "deleted"]

    @_serialize_state
    def setup_project(
        self,
        repository_path: str | Path | None = None,
        *,
        test_command: str | None = None,
        preview_directory: str | None = None,
        checks: list[dict[str, Any]] | None = None,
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
        if checks is not None:
            config["checks"] = normalize_checks_config(checks)
        if preview_directory is not None:
            clean_dir = preview_directory.strip().strip("/")
            if clean_dir and (Path(clean_dir).is_absolute() or ".." in Path(clean_dir).parts):
                raise ValueError("Preview directory must be a relative path inside the project.")
            config["previewDirectory"] = clean_dir or None
        state = self.load()
        state["projectConfig"] = config
        self.save(state)
        return {"repository": repository, "config": config}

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

    @_serialize_state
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
        tasks = [task for task in state.get("tasks", []) if task["status"] != "deleted"]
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

    @_serialize_state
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
        worktree_root = Path(worktree).resolve(strict=True)
        preview_root = (worktree_root / preview_dir).resolve(strict=True)
        if not preview_root.is_relative_to(worktree_root) or not (preview_root / "index.html").is_file():
            raise RuntimeError(
                f"No safe static preview found in {preview_dir}/. Run agc setup to configure a preview directory, "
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

    def _maybe_start_preview(
        self,
        task: dict[str, Any],
        *,
        port: int,
        enabled: bool,
    ) -> dict[str, Any] | None:
        worktree = task.get("worktree")
        if enabled and worktree and self._has_configured_preview(worktree):
            return self.preview(task["id"], port=port)
        return None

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
        reviewed = self.review(running["id"], run_checks=False)
        preview_info = self._maybe_start_preview(reviewed, port=port, enabled=start_preview)
        return {"task": self.get(running["id"]), "preview": preview_info}

    @_serialize_state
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
        reviewed = self.review(tid, run_checks=False)
        preview_info = self._maybe_start_preview(reviewed, port=port, enabled=start_preview)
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
        task, already_up_to_date, patch = self._sync_worktree(task_id, resolve_with_agent)
        tid = task["id"]
        if already_up_to_date:
            return {"task": task, "alreadyUpToDate": True, "usedAgent": False, "preview": None}
        if patch is None:
            preview_info = self._maybe_start_preview(task, port=port, enabled=start_preview)
            return {"task": self.get(tid), "alreadyUpToDate": False, "usedAgent": False, "preview": preview_info}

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
        reviewed = self.review(tid, run_checks=False)
        preview_info = self._maybe_start_preview(reviewed, port=port, enabled=start_preview)
        return {"task": self.get(tid), "alreadyUpToDate": False, "usedAgent": True, "preview": preview_info}

    @_serialize_state
    def _sync_worktree(
        self, task_id: str | None, resolve_with_agent: bool
    ) -> tuple[dict[str, Any], bool, str | None]:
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
            return task, True, None

        commit_if_dirty(worktree, f"Task {task['id']}: {task['description']}")

        if rebase_onto_main(worktree):
            task["baseCommit"] = new_main
            if task["status"] in {"awaiting_approval", "sandbox_failed", "changes_requested"}:
                task["status"] = "sandbox_ready"
            task["updatedAt"] = utc_now()
            msg = f"Rebased {branch} onto main ({new_main[:7]})."
            task["events"].append({"at": task["updatedAt"], "type": "rebased", "message": msg})
            self.save(state)
            self.log(task, msg)
            return task, False, None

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
        return task, False, patch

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
            self.review(tid)
        return self.accept_and_merge(tid)

    def create(
        self, description: str, *, agent: str | None = None, submission: tuple[str, str] | None = None
    ) -> dict[str, Any]:
        if not description or not description.strip():
            raise ValueError("Task description is required.")
        selected_agent = normalize_agent(agent)
        with self._state_store.locked():
            state = self.load()
            if submission is None:
                task_id = format_task_id(state["nextSequence"])
                state["nextSequence"] += 1
            else:
                task_id, fingerprint = submission
                existing = next((task for task in state["tasks"] if task["id"] == task_id), None)
                if existing is not None:
                    if existing.get("submissionFingerprint") != fingerprint:
                        raise ValueError("This request key has already been used with different task data.")
                    return existing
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
            if submission is not None:
                task["submissionFingerprint"] = fingerprint
            state["tasks"].append(task)
            self.save(state)
        self.log(task, f"Task created (agent: {selected_agent}).")
        return task

    @_serialize_state
    def finish_task_save(self, task_id: str) -> None:
        """Publish a web task after its attachments have been saved."""
        state = self.load()
        task = self._find_task(state, task_id)
        if not task.get("savedWithoutRun"):
            task["savedWithoutRun"] = True
            self.save(state)

    @_serialize_state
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

    @_serialize_state
    def attach_repository(self, repository_path: str | Path) -> str:
        if not repository_path:
            raise ValueError("Repository path is required.")
        repository = run_git(Path(repository_path).resolve(), ["rev-parse", "--show-toplevel"])
        if self._repository is not None and repository != self._repository:
            raise ValueError(f"Project {self.project_id} is pinned to {self._repository}.")
        prepare_project_sandbox(Path(repository))
        if run_git(repository, ["status", "--porcelain"]).strip():
            raise RuntimeError("Repository must be clean before attaching it to the controller.")
        return self.record_repository(repository)

    @_serialize_state
    def record_repository(self, repository: str) -> str:
        """Store an already verified checkout without changing its files."""
        if self._repository is not None and repository != self._repository:
            raise ValueError(f"Project {self.project_id} is pinned to {self._repository}.")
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
                raise RuntimeError("Attach a Git repository before running a task.")
            worktree, branch, base_commit = create_task_worktree(repository, task["id"], task["description"])
            task["worktree"] = worktree
            task["branch"] = branch
            task["baseCommit"] = base_commit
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
        run: dict[str, Any] | None = None,
        attachment_directory: Path | None = None,
        reply_file: Path | None = None,
        codex_home: Path | None = None,
    ) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        if not task.get("worktree"):
            raise RuntimeError(f"Run {task_id} first to create its isolated worktree.")
        if run is not None and (
            self.project_id is None
            or run.get("project_id") != self.project_id
            or run.get("task_id") != task["id"]
            or not belongs_to_project(task["worktree"], state["repository"])
        ):
            raise ValueError("The run does not belong to this project's task worktree")
        selected_agent = normalize_agent(agent or task.get("agent"))
        return build_agent_invocation(
            selected_agent, task["worktree"], args or [], run=run, attachment_directory=attachment_directory,
            reply_file=reply_file, codex_home=codex_home,
        )

    @contextmanager
    def managed_worktree(self, task_id: str, agent: str, *, follow_up: bool = False):
        """Hold controller writes while a managed run uses the task worktree."""
        with self._state_store.locked():
            task = self.get(task_id)
            if task["agent"] != agent:
                raise RuntimeError("Managed runs require a task assigned to the matching agent.")
            if follow_up and task["status"] in {"sandbox_ready", "sandbox_failed", "changes_requested"}:
                if not task.get("worktree"):
                    raise RuntimeError("The session's task worktree is unavailable.")
                yield task
                return
            if task["status"] not in {"queued", "planned"}:
                raise RuntimeError("Managed runs require a fresh task assigned to the matching agent.")
            if task["status"] == "queued":
                self.plan(task_id)
            yield self.run(task_id)

    @contextmanager
    def locked_task(self, task_id: str):
        """Read a task while serializing operations that change its lifecycle."""
        with self._state_store.locked():
            task = self.get(task_id)
            if task["id"] != task_id:
                raise KeyError(task_id)
            yield task

    @_serialize_state
    def archive_task(self, task_id: str, *, delete: bool = False) -> None:
        state = self.load()
        task = self._find_task(state, task_id)
        status = "deleted" if delete else "closed"
        if task["status"] == status:
            return
        if task["status"] == "deleted":
            raise KeyError(task_id)
        if not delete:
            task["closedFrom"] = task["status"]
        task["status"] = status
        task["updatedAt"] = utc_now()
        message = "Task removed from the project list." if delete else "Task closed."
        task["events"].append({"at": task["updatedAt"], "type": status, "message": message})
        if state.get("activeTaskId") == task_id:
            state["activeTaskId"] = None
        self.save(state)

    @_serialize_state
    def reopen_task(self, task_id: str) -> None:
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] == "deleted":
            raise KeyError(task_id)
        if task["status"] != "closed":
            return
        previous = task.pop("closedFrom", None)
        if previous is None:
            statuses = {*ACTIVE_STATUSES, "accepted", "merged", "rejected"}
            previous = next(
                (event["type"] for event in reversed(task["events"]) if event["type"] in statuses),
                "sandbox_ready" if task.get("worktree") else "queued",
            )
        task["status"] = previous
        task["updatedAt"] = utc_now()
        task["events"].append({"at": task["updatedAt"], "type": "reopened", "message": "Task reopened."})
        self.save(state)

    def launch(
        self,
        task_id: str,
        *,
        agent: str | None = None,
        args: list[str] | None = None,
    ) -> dict[str, Any]:
        task = self.get(task_id)
        if task["status"] != "sandbox_ready":
            raise RuntimeError(f"Cannot launch an agent while {task_id} is {task['status']}.")
        original_agent = task.get("agent")
        selected_agent = normalize_agent(agent or original_agent)
        worktree = task["worktree"]
        extra_args = list(args or [])
        started_at = utc_now()
        result = self.execute_agent(selected_agent, worktree, extra_args)
        exit_code = int(result.get("exitCode", 1))
        event_type = "agent_completed" if exit_code == 0 else "agent_failed"
        message = (
            f"Agent {selected_agent} session finished in {worktree}."
            if exit_code == 0
            else f"Agent {selected_agent} session exited with code {exit_code}."
        )
        with self._state_store.locked():
            state = self.load()
            task = self._find_task(state, task_id)
            completed_at = utc_now()
            if task.get("agent") == original_agent:
                task["agent"] = selected_agent
            task["lastAgentRun"] = {
                "agent": selected_agent,
                "args": extra_args,
                "exitCode": exit_code,
                "startedAt": started_at,
                "completedAt": completed_at,
            }
            task["updatedAt"] = completed_at
            task["events"].append({"at": completed_at, "type": event_type, "message": message})
            self.save(state)
        self.log(task, message)
        return task

    def sandbox(self, task_id: str, command: list[str]) -> dict[str, Any]:
        if not command:
            raise ValueError("A sandbox command is required.")
        return self._review(task_id, run_checks=True, manual_command=list(command))

    @staticmethod
    def _evaluate_review(task: dict[str, Any], state: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        return evaluate_review_snapshot(
            snapshot,
            worktree=task.get("worktree"),
            base_commit=task.get("baseCommit"),
            repository=state.get("repository"),
            project_config=state.get("projectConfig"),
        )

    def _assert_verified_for_acceptance(
        self, task: dict[str, Any], state: dict[str, Any], *, action: str
    ) -> dict[str, Any]:
        snapshot = task.get("review") or {}
        evaluation = self._evaluate_review(task, state, snapshot)
        if not evaluation["canAccept"]:
            reason = " ".join(evaluation["acceptanceBlockers"]) or "Review snapshot is not valid."
            raise RuntimeError(f"Cannot {action} {task['id']}: {reason}")
        return snapshot

    def approve(self, task_id: str) -> dict[str, Any]:
        def work(task: dict[str, Any], state: dict[str, Any]) -> str:
            self._assert_verified_for_acceptance(task, state, action="approve")
            return "Accepted. In this prototype no Git commit or merge is performed."

        return self._transition(task_id, {"awaiting_approval", "sandbox_failed"}, "accepted", work)

    def preview_diff(self, task_id: str) -> dict[str, Any]:
        """Read the current diff and file list without writing state or overwriting a snapshot."""
        state = self.load()
        task = self._find_task(state, task_id)
        worktree = task.get("worktree")
        base_commit = task.get("baseCommit")
        repository = state.get("repository")
        if not worktree or not base_commit:
            raise RuntimeError("Run a task before reviewing it.")
        if not Path(worktree).is_dir():
            raise RuntimeError(f"Worktree for {task['id']} is unavailable.")
        if repository and not belongs_to_project(worktree, repository):
            raise RuntimeError(f"Worktree for {task['id']} is outside the registered project.")
        return {"task": task, "review": capture_worktree_review(worktree, base_commit)}

    def review(self, task_id: str, *, run_checks: bool = True) -> dict[str, Any]:
        return self._review(task_id, run_checks=run_checks)

    def _review(
        self, task_id: str, *, run_checks: bool, manual_command: list[str] | None = None
    ) -> dict[str, Any]:
        with self._state_store.locked():
            state = self.load()
            task = self._find_task(state, task_id)
            local_task_id = task["id"]
            start_status = task["status"]
            if manual_command is not None and start_status not in REVIEWABLE_STATUSES:
                raise RuntimeError(f"Cannot run a sandbox command while {task_id} is {start_status}.")
            worktree = task.get("worktree")
            base_commit = task.get("baseCommit")
            repository = state.get("repository")
            if not worktree or not base_commit:
                raise RuntimeError("Run a task before reviewing it.")
            if not Path(worktree).is_dir():
                raise RuntimeError(f"Worktree for {local_task_id} is unavailable.")
            if repository and not belongs_to_project(worktree, repository):
                raise RuntimeError(f"Worktree for {local_task_id} is outside the registered project.")
            project_config = state.get("projectConfig")
            runnable_checks, skipped_checks = resolve_configured_checks(project_config)
            config_version = checks_config_version(project_config)
            if manual_command is not None and not any(check["command"] == manual_command for check in runnable_checks):
                runnable_checks.append({"name": "manual sandbox command", "command": manual_command})

        with materialize_review_workspace(worktree, base_commit) as (frozen_dir, scratch_dir, resolved_base):
            captured = capture_frozen_workspace_review(frozen_dir, resolved_base)
            captured["mergeTree"] = review_merge_tree(frozen_dir, scratch_dir)
            if not run_checks or not runnable_checks:
                snapshot_skipped = list(skipped_checks)
                if not run_checks:
                    for item in runnable_checks:
                        snapshot_skipped.append(
                            {
                                "name": item["name"],
                                "command": list(item["command"]),
                                "reason": "Offline checks were not executed for this snapshot.",
                            }
                        )
                    verification = "not_run"
                else:
                    verification = "skipped"
                with self._state_store.locked():
                    state = self.load()
                    current = self._find_task(state, local_task_id)
                    self._assert_review_target(current, worktree, base_commit, start_status)
                    existing_review = current.get("review")
                    if (
                        not run_checks
                        and isinstance(existing_review, dict)
                        and existing_review.get("checksRun")
                        and existing_review.get("mergeTree") == captured["mergeTree"]
                        and existing_review.get("reviewVersion") == captured["reviewVersion"]
                        and existing_review.get("baseCommit") == captured["baseCommit"]
                        and existing_review.get("checksConfigVersion") == config_version
                    ):
                        return current
                    return self._persist_review_snapshot(
                        state,
                        current,
                        captured,
                        checks_config_ver=config_version,
                        checks_run=False,
                        checks=[],
                        skipped_checks=snapshot_skipped,
                        errors=[],
                        verification=verification,
                        update_status=run_checks,
                    )

            check_results: list[dict[str, Any]] = []
            errors: list[str] = []
            use_docker = self.execute_sandbox is default_sandbox_executor
            readonly_workspace: Path | None = None
            for idx, check in enumerate(runnable_checks):
                started_at = utc_now()
                cmd = list(check["command"])
                try:
                    check_workspace = readonly_workspace or scratch_dir / f"check-{idx}"
                    if readonly_workspace is None:
                        shutil.copytree(
                            frozen_dir, check_workspace, symlinks=True, ignore=shutil.ignore_patterns(".git")
                        )
                    if use_docker:
                        readonly_workspace = check_workspace
                        result = default_sandbox_executor(str(check_workspace), cmd, review_snapshot=True)
                    else:
                        result = self.execute_sandbox(str(check_workspace), cmd)
                    exit_code: int | None = int(result.get("exitCode", 1))
                    output = str(result.get("output", ""))[:MAX_OUTPUT_CHARS]
                    completed_at = utc_now()
                    if exit_code == 0:
                        status = "passed"
                        error_msg = None
                    else:
                        status = "failed"
                        error_msg = f"Offline check '{check['name']}' failed with exit code {exit_code}."
                        errors.append(error_msg)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    exit_code = None
                    output = ""
                    completed_at = utc_now()
                    status = "error"
                    error_msg = f"Offline check '{check['name']}' encountered an error: {exc}"
                    errors.append(error_msg)
                check_results.append(
                    {
                        "name": check["name"],
                        "command": cmd,
                        "status": status,
                        "exitCode": exit_code,
                        "output": output,
                        "error": error_msg,
                        "startedAt": started_at,
                        "completedAt": completed_at,
                    }
                )

        with self._state_store.locked():
            state = self.load()
            current = self._find_task(state, local_task_id)
            self._assert_review_target(current, worktree, base_commit, start_status)
            try:
                after = worktree_review_fingerprint(worktree, base_commit)
            except (OSError, RuntimeError):
                changed_during_checks = True
            else:
                changed_during_checks = after["reviewVersion"] != captured["reviewVersion"]
            config_changed_during_checks = checks_config_version(state.get("projectConfig")) != config_version
            if changed_during_checks:
                verification = "stale"
                errors.append("The worktree changed while offline checks were running.")
            elif config_changed_during_checks:
                verification = "stale"
                errors.append("The configured offline checks changed while checks were running.")
            elif any(item["status"] in {"failed", "error"} for item in check_results):
                verification = "failed"
            else:
                verification = "passed"
            reviewed = self._persist_review_snapshot(
                state,
                current,
                captured,
                checks_config_ver=config_version,
                checks_run=True,
                checks=check_results,
                skipped_checks=skipped_checks,
                errors=errors,
                verification=verification,
                update_status=True,
                manual_command=manual_command,
            )
            if manual_command is not None and verification == "stale":
                if changed_during_checks:
                    raise RuntimeError(f"The worktree changed while checks were running for {task_id}.")
                raise RuntimeError(errors[-1])
            return reviewed

    @staticmethod
    def _assert_review_target(task: dict[str, Any], worktree: str, base: str, start_status: str) -> None:
        same_status = task["status"] == start_status or (
            start_status in REVIEWABLE_STATUSES and task["status"] in REVIEWABLE_STATUSES
        )
        if not same_status or task.get("worktree") != worktree or task.get("baseCommit") != base:
            raise RuntimeError(f"The task changed while reviewing {task['id']}. Run review again.")

    def _persist_review_snapshot(
        self,
        state: dict[str, Any],
        task: dict[str, Any],
        captured: dict[str, Any],
        *,
        checks_config_ver: str,
        checks_run: bool,
        checks: list[dict[str, Any]],
        skipped_checks: list[dict[str, Any]],
        errors: list[str],
        verification: str,
        update_status: bool,
        manual_command: list[str] | None = None,
    ) -> dict[str, Any]:
        created_at = utc_now()
        snapshot_id = f"rev-{uuid4().hex}"
        snapshot: dict[str, Any] = {
            "snapshotId": snapshot_id,
            "createdAt": created_at,
            **captured,
            "checksConfigVersion": checks_config_ver,
            "checksRun": checks_run,
            "checks": checks,
            "skippedChecks": skipped_checks,
            "errors": errors,
            "verification": verification,
        }
        self._state_store.save_review_snapshot(task["id"], snapshot_id, snapshot)
        task["review"] = snapshot
        task.setdefault("reviewSnapshots", []).append(
            {
                "snapshotId": snapshot_id,
                "reviewVersion": snapshot["reviewVersion"],
                "checksConfigVersion": checks_config_ver,
                "createdAt": created_at,
                "verification": verification,
            }
        )
        if update_status and task["status"] in REVIEWABLE_STATUSES:
            if verification in {"passed", "skipped"}:
                task["status"] = "awaiting_approval"
            elif verification == "failed":
                task["status"] = "sandbox_failed"
        if manual_command is not None:
            manual_result = next(item for item in checks if item["command"] == manual_command)
            task["sandbox"] = {
                **{key: manual_result[key] for key in ("command", "exitCode", "output", "startedAt", "completedAt")},
                **{key: snapshot[key] for key in ("baseCommit", "taskHead", "reviewVersion", "checksConfigVersion")},
            }
        task["updatedAt"] = created_at
        message = (
            f"Review snapshot {snapshot_id} captured for {snapshot['reviewVersion']} "
            f"(verification: {verification}); no worktree files were changed."
        )
        task["events"].append({"at": created_at, "type": "reviewed", "message": message})
        self.save(state)
        self.log(task, f"{message}\n{snapshot['stat']}")
        return task

    def inspect_review(self, task_id: str, *, snapshot_id: str | None = None) -> dict[str, Any] | None:
        """Read an immutable review snapshot and evaluate live staleness without mutating state."""
        state = self.load()
        task = self._find_task(state, task_id)
        if snapshot_id is not None:
            snapshot = self._state_store.load_review_snapshot(task["id"], snapshot_id)
        else:
            stored = task.get("review")
            if not isinstance(stored, dict):
                return None
            stored_id = stored.get("snapshotId")
            if isinstance(stored_id, str):
                try:
                    snapshot = self._state_store.load_review_snapshot(task["id"], stored_id)
                except KeyError:
                    snapshot = dict(stored)
            else:
                snapshot = dict(stored)
        evaluation = self._evaluate_review(task, state, snapshot)
        latest = task.get("review") or {}
        if evaluation["canAccept"]:
            if snapshot.get("snapshotId") != latest.get("snapshotId"):
                evaluation["acceptanceBlockers"].append("A newer review snapshot is available.")
            if task["status"] != "awaiting_approval":
                evaluation["acceptanceBlockers"].append("The task is not awaiting approval.")
            evaluation["canAccept"] = not evaluation["acceptanceBlockers"]
        return {"taskId": task["id"], "snapshot": snapshot, "evaluation": evaluation}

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

    @_serialize_state
    def accept_and_merge(self, task_id: str) -> dict[str, Any]:
        state = self.load()
        task = self._find_task(state, task_id)
        if task["status"] not in {"awaiting_approval", "sandbox_failed"}:
            raise RuntimeError(f"Cannot accept and merge {task_id} while it is {task['status']}.")
        repository = state.get("repository")
        worktree = task.get("worktree")
        branch = task.get("branch")
        base_commit = task.get("baseCommit")
        if not repository or not worktree or not branch or not base_commit:
            raise RuntimeError(
                "Task is missing the repository, worktree, branch, or base commit needed for merge."
            )
        snapshot = self._assert_verified_for_acceptance(task, state, action="accept and merge")
        with materialize_review_workspace(worktree, base_commit) as (workspace, scratch, resolved_base):
            frozen = worktree_review_fingerprint(workspace, resolved_base)
            tree = review_merge_tree(workspace, scratch)
            if frozen["reviewVersion"] != snapshot["reviewVersion"] or tree != snapshot["mergeTree"]:
                raise RuntimeError(f"Cannot accept and merge {task_id}: worktree changed after offline checks ran.")
            task["commit"] = merge_reviewed_tree(
                repository, workspace, tree, frozen["taskHead"], base_commit, f"Task {task['id']}: {task['description']}"
            )
        task["status"] = "merged"
        task["updatedAt"] = utc_now()
        message = f"Accepted and fast-forward merged {branch} into main at {task['commit']}."
        try:
            live = worktree_review_fingerprint(worktree, base_commit)
        except (OSError, RuntimeError):
            live = {}
        if live.get("reviewVersion") == snapshot["reviewVersion"]:
            task["cleanup"] = self._cleanup_task_resources(state, task, force_branch_delete=False)
            message += " Worktree, task branch, and preview container cleaned up."
        else:
            task["retainWorktree"] = True
            message += " The worktree changed during merge and was kept."
        task["events"].append({"at": task["updatedAt"], "type": "merged", "message": message})
        self.save(state)
        self.log(task, message)
        return task

    @_serialize_state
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
                task["review"] = review_snapshot(wt_str, base_commit)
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

    @_serialize_state
    def cleanup_finished(self) -> dict[str, Any]:
        state = self.load()
        repository = state.get("repository")
        active_ids = {t["id"] for t in state["tasks"] if t["status"] in ACTIVE_STATUSES}
        retained_ids = active_ids | {
            t["id"] for t in state["tasks"]
            if t.get("worktree") and (t["status"] in ARCHIVED_STATUSES or t.get("retainWorktree"))
        }
        if state.get("activeTaskId") and state["activeTaskId"] not in active_ids:
            state["activeTaskId"] = None
        has_active_codex = any(t.get("agent") == "codex" for t in state["tasks"] if t["id"] in active_ids)

        cleaned_worktrees: list[str] = []
        cleaned_branches: list[str] = []
        for entry in state["tasks"]:
            if entry["id"] in retained_ids:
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
            orphan_ids = remove_orphan_worktrees(Path(repository), retained_ids)
            cleaned_worktrees.extend(tid for tid in orphan_ids if tid not in cleaned_worktrees)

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
                task["cleanedWorktree"], worktree_removed = remove_task_worktree(repo_path, worktree)
                task["worktree"] = None
            if branch:
                branch_removed = delete_task_branch(repo_path, branch, force=force_branch_delete)

        return {
            "worktreeRemoved": worktree_removed,
            "branchRemoved": branch_removed,
            "removedContainers": removed_containers,
        }

    def log(self, task: dict[str, Any], message: str) -> None:
        self._state_store.append_log(task["id"], f"{utc_now()} {message}")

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

    def _find_task(self, state: dict[str, Any], task_id: str) -> dict[str, Any]:
        normalized = normalize_task_id(task_id)
        for entry in state["tasks"]:
            if entry["id"] == normalized:
                return entry
        raise KeyError(f"Unknown task: {normalized}")

    @_serialize_state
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
