"""Expose project conversations to the authenticated owner."""

import re
import subprocess
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from .runners import MANAGED_AGENT_ADAPTER


class SessionTask(BaseModel):
    task_id: str = Field(max_length=128)


class SessionMessage(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class SeenTurn(BaseModel):
    run_id: str = Field(min_length=1, max_length=128)


class DecisionAnswer(BaseModel):
    run_id: str = Field(min_length=1, max_length=128)
    option_id: str = Field(min_length=1, max_length=128)


def conversation_routes(
    runs, registry, folders, host_id, require_origin, failure, *, preview_origin: str | None = None,
) -> APIRouter:
    from psycopg.errors import UniqueViolation

    from .postgres_agents import PostgresAgentStore
    from .postgres_conversations import PostgresConversationStore
    from .postgres_decisions import DecisionStale, InvalidDecisionAnswer, PostgresDecisionStore
    from .postgres_runs import IdempotencyConflict
    from .postgres_task_attachments import PostgresTaskAttachmentStore

    store = PostgresConversationStore(runs.dsn)
    uploads = PostgresTaskAttachmentStore(runs.dsn)
    decisions = PostgresDecisionStore(runs.dsn)
    agents = PostgresAgentStore(runs.dsn)
    router = APIRouter()

    def key_from(request: Request) -> str:
        keys = request.headers.getlist("Idempotency-Key")
        if len(keys) != 1 or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", keys[0]):
            raise failure(400, "invalid_idempotency_key", "A valid Idempotency-Key is required.")
        return keys[0]

    def get_project(project_id: str):
        try:
            return registry.get_approved(project_id, folders)
        except KeyError:
            raise failure(404, "project_not_found", "Project not found.") from None
        except (OSError, ValueError):
            raise failure(409, "project_unavailable", "This project is outside the approved folder or unavailable.") from None

    def get_session(session_id: str, *, require_open: bool = False):
        row = store.get(session_id)
        if row is None:
            raise failure(404, "session_not_found", "Session not found.")
        project = get_project(row["project_id"])
        if require_open and row.get("lifecycle") == "closed":
            raise failure(409, "session_closed", "Reopen this session before continuing.")
        return row, project

    def task_context(project, task_id: str | None):
        if task_id is None:
            return None
        try:
            task = project.get(task_id)
        except (KeyError, ValueError):
            return None
        return task if task.get("id") == task_id and task["status"] != "deleted" else None

    def preview_directory(project, task) -> Path | None:
        if project is None or task is None or not task.get("worktree"):
            return None
        configured = project.load().get("projectConfig") or {}
        relative = str(configured.get("previewDirectory") or "dist").strip("/")
        if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
            return None
        worktree = Path(task["worktree"]).resolve()
        directory = (worktree / relative).resolve()
        if not directory.is_relative_to(worktree):
            return None
        if not (directory / "index.html").is_file():
            return None
        return directory

    def view(row, name: str, task, project=None) -> dict:
        project_id = row["project_id"]
        return {
            "session_id": row["session_id"],
            "project_id": project_id,
            "project_name": name,
            "closed": row.get("lifecycle") == "closed",
            "task_attached": row["task_id"] is not None,
            "task_id": f"{project_id}:{task['id']}" if task else None,
            "task_description": task["description"] if task else None,
            "worktree_ready": bool(task and task.get("worktree")),
            "branch": task.get("branch") if task else None,
            "can_preview": bool(preview_origin and preview_directory(project, task)),
            "has_static_build": bool(preview_directory(project, task)),
            "preview_configured": preview_origin is not None,
            "preview_url": (
                f"{preview_origin}/" if preview_origin and row.get("preview_enabled") and task else None
            ),
            "state": row.get("state"),
            "updated_at": row.get("updated_at", row.get("created_at")),
        }

    def session_page(project_id: str | None, offset: int, *, attention_only: bool = False, closed: bool = False):
        entries, _ = registry.list()
        eligible = [
            entry["project_id"] for entry in entries
            if (project_id is None or entry["project_id"] == project_id)
            and Path(entry["repository"]).is_relative_to(folders.root)
        ]
        rows = store.list(eligible, offset=offset, attention_only=attention_only, closed=closed) if eligible else []
        projects = {}
        sessions = []
        for row in rows[:50]:
            identifier = row["project_id"]
            try:
                if identifier not in projects:
                    projects[identifier] = registry.get_approved(identifier, folders)
            except (KeyError, OSError, ValueError):
                continue
            project = projects[identifier]
            task = task_context(project, row["task_id"])
            if not attention_only or task is not None:
                session = view(row, Path(project.load()["repository"]).name, task, project)
                if attention_only:
                    session["inbox_reason"] = row["inbox_reason"]
                sessions.append(session)
        return {"sessions": sessions, "next_offset": offset + 50 if len(rows) > 50 else None}

    def eligible_project_ids():
        return [
            entry["project_id"] for entry in registry.list()[0]
            if Path(entry["repository"]).is_relative_to(folders.root)
        ]

    @router.get("/sessions")
    def list_sessions(project_id: str | None = None, offset: int = Query(default=0, ge=0), closed: bool = False):
        return session_page(project_id, offset, closed=closed)

    @router.get("/inbox")
    def inbox(offset: int = Query(default=0, ge=0)):
        result = session_page(None, offset, attention_only=True)
        if offset == 0:
            result.update(store.inbox_counts(eligible_project_ids()))
        return result

    @router.get("/inbox/count")
    def inbox_count():
        return store.inbox_counts(eligible_project_ids())

    @router.post("/sessions/{session_id}/seen", status_code=204, dependencies=[Depends(require_origin)])
    def mark_seen(session_id: str, body: SeenTurn):
        row, project = get_session(session_id)
        if task_context(project, row["task_id"]) is not None:
            store.mark_seen(session_id, body.run_id)

    @router.post("/projects/{project_id}/sessions", status_code=201, dependencies=[Depends(require_origin)])
    def create_session(project_id: str, request: Request):
        key = key_from(request)
        get_project(project_id)
        digest = sha256(f"{project_id}:{key}".encode()).hexdigest()[:32]
        session_id = f"session-{digest}"
        store.create(session_id, project_id)
        return {"session_id": session_id}

    @router.get("/sessions/{session_id}")
    def session_details(session_id: str, offset: int = Query(default=0, ge=0)):
        row, project = get_session(session_id)
        task = task_context(project, row["task_id"])
        turns = store.turns(row["project_id"], task["id"], offset=offset) if task else []
        decision = (
            decisions.open_for_run(turns[0]["run_id"])
            if turns and offset == 0 and turns[0]["state"] == "waiting_for_decision" else None
        )
        if decision and decision["kind"] == "worktree_write":
            agent = agents.get_agent(decision["agent_id"])
            decision["write_enabled_for_next_turn"] = bool(
                agent and agent["permissions"].get("worktree_write") is True
            )
        name = Path(project.load()["repository"]).name
        return {
            **view(row, name, task, project),
            "state": turns[0]["state"] if turns and offset == 0 else None,
            "turns": list(reversed(turns[:20])),
            "decision": decision,
            "next_offset": offset + 20 if len(turns) > 20 else None,
            "can_send": row.get("lifecycle") != "closed" and (row["task_id"] is None or _can_send(task)),
        }

    def change_lifecycle(session_id: str, lifecycle: str):
        with store.lock_session(session_id):
            row, _ = get_session(session_id)
            if lifecycle != "open" and row["task_id"] is not None and runs.has_pending_task_run(
                row["project_id"], row["task_id"],
            ):
                raise failure(409, "session_busy", "Wait for the current agent turn to finish.")
            store.set_lifecycle(session_id, lifecycle)

    @router.post("/sessions/{session_id}/close", status_code=204, dependencies=[Depends(require_origin)])
    def close_session(session_id: str):
        change_lifecycle(session_id, "closed")

    @router.post("/sessions/{session_id}/reopen", status_code=204, dependencies=[Depends(require_origin)])
    def reopen_session(session_id: str):
        change_lifecycle(session_id, "open")

    @router.post("/sessions/{session_id}/delete", status_code=204, dependencies=[Depends(require_origin)])
    def delete_session(session_id: str):
        change_lifecycle(session_id, "deleted")

    @router.post(
        "/sessions/{session_id}/decisions/{decision_id}/answer",
        status_code=204, dependencies=[Depends(require_origin)],
    )
    def answer_decision(session_id: str, decision_id: str, body: DecisionAnswer, request: Request):
        key = key_from(request)
        row, project = get_session(session_id)
        task = task_context(project, row["task_id"])
        run = runs.get_run(body.run_id)
        if task is None or run is None or (
            run["project_id"], run["task_id"], run["host_id"]
        ) != (row["project_id"], task["id"], host_id):
            raise failure(404, "decision_not_found", "Decision not found in this session.")
        try:
            decisions.answer(decision_id, run_id=body.run_id, idempotency_key=key, option_id=body.option_id)
        except (DecisionStale, IdempotencyConflict):
            raise failure(409, "decision_stale", "This decision changed. Refresh the session.") from None
        except InvalidDecisionAnswer:
            raise failure(422, "invalid_decision_answer", "Choose one of the listed options.") from None

    @router.post("/sessions/{session_id}/task", dependencies=[Depends(require_origin)])
    def attach_task(session_id: str, body: SessionTask):
        project_id, _, task_id = body.task_id.partition(":")
        try:
            with store.lock_session(session_id):
                row, project = get_session(session_id, require_open=True)
                if project_id != row["project_id"]:
                    raise failure(404, "task_not_found", "Choose a task from this project.")
                with project.locked_task(task_id) as task:
                    if task["status"] == "deleted":
                        raise KeyError(task_id)
                    attached = store.attach(session_id, project_id, task_id)
        except (KeyError, ValueError):
            raise failure(404, "task_not_found", "Task not found.") from None
        except UniqueViolation:
            raise failure(409, "task_already_attached", "This task already has a session. Open it from Sessions.") from None
        if attached is None:
            raise failure(409, "session_already_attached", "This session already has a task.")
        return {"session_id": session_id}

    @router.post("/sessions/{session_id}/preview", dependencies=[Depends(require_origin)])
    def start_preview(session_id: str):
        if preview_origin is None:
            raise failure(503, "preview_unavailable", "Configure a separate private AGC_PREVIEW_ORIGIN to open previews.")
        row, project = get_session(session_id, require_open=True)
        task = task_context(project, row["task_id"])
        if task is None or not task.get("worktree"):
            raise failure(409, "preview_not_ready", "The task worktree is not ready yet.")
        if runs.has_pending_task_run(row["project_id"], task["id"]):
            raise failure(409, "preview_busy", "Wait for the current agent turn to finish before opening the preview.")
        if preview_directory(project, task) is None:
            raise failure(409, "preview_not_available", "This task does not have a configured static preview build.")
        try:
            result = project.preview(task["id"])
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            raise failure(502, "preview_failed", f"Could not start the preview: {error}") from None
        store.enable_preview(session_id)
        return {"url": f"{preview_origin}/", "port": result["port"]}

    def attach_session_workspace(session_id: str, project, project_id: str, text: str) -> str:
        # A stable ID lets the next attempt recover if the API stopped after creating the task.
        fingerprint = sha256(f"agent-control:session-task:{session_id}".encode()).hexdigest()
        task_id = f"task-{fingerprint[:32]}"
        title = text.splitlines()[0][:120].strip()
        project.create(title, agent=MANAGED_AGENT_ADAPTER, submission=(task_id, fingerprint))
        if store.attach(session_id, project_id, task_id) is None:
            raise failure(409, "session_already_attached", "The session changed. Refresh and try again.")
        return task_id

    @router.post("/sessions/{session_id}/messages", status_code=202, dependencies=[Depends(require_origin)])
    def send_message(session_id: str, body: SessionMessage, request: Request):
        key = key_from(request)
        text = body.text.strip()
        if not text or "\x00" in text:
            raise failure(422, "invalid_message", "Enter a message.")
        with store.lock_session(session_id):
            return queue_message(session_id, text, key)

    def queue_message(session_id: str, text: str, key: str):
        row, project = get_session(session_id, require_open=True)
        project_id, task_id = row["project_id"], row["task_id"]
        scope = f"owner:message:{session_id}"

        def replay():
            saved = runs.find_request(scope, key)
            if saved is not None and saved["instruction"] != text:
                raise failure(409, "idempotency_conflict", "This message key was already used with different text.")
            return saved

        def require_idle():
            if runs.has_pending_task_run(project_id, task_id):
                raise failure(409, "session_busy", "Wait for the current turn to finish.")

        run = replay()
        if run is None and task_id is None:
            task_id = attach_session_workspace(session_id, project, project_id, text)
        if run is None and runs.has_pending_task_run(project_id, task_id):
            run = replay()
            if run is None:
                raise failure(409, "session_busy", "Wait for the current turn to finish.")
        if run is None:
            try:
                with project.locked_task(task_id) as task:
                    run = replay()
                    if run is None:
                        require_idle()
                        if not _can_send(task):
                            raise failure(409, "task_unavailable", "This task cannot start another turn.")
                        files = uploads.read(project_id, task_id) if task.get("savedWithoutRun") else None
                        if files is None:
                            previous = runs.latest_task_runs(project_id, [task_id]).get(task_id)
                            files = runs.run_attachments(previous) if previous else {}
                        run = runs.enqueue_run(
                            f"run-{uuid4().hex}", agent_id=MANAGED_AGENT_ADAPTER, project_id=project_id,
                            task_id=task_id, host_id=host_id, instruction=text, request_scope=scope,
                            idempotency_key=key, attachments=files,
                        )
            except KeyError:
                raise failure(404, "task_or_agent_unavailable", "The task or its Codex agent is unavailable.") from None
        return {"run_id": run["run_id"], "state": run["state"]}

    return router


def _can_send(task) -> bool:
    return bool(
        task and task["agent"] == MANAGED_AGENT_ADAPTER
        and task["status"] in {"queued", "planned", "sandbox_ready", "sandbox_failed", "changes_requested"}
    )
