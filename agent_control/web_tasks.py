"""Accept owner task submissions and handle their lifecycle."""

from asyncio import to_thread
from base64 import b64decode
from hashlib import sha256
import json
import re
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StrictBool
from starlette.requests import ClientDisconnect

from .runners import MANAGED_AGENT_ADAPTER
from .task_attachments import MAX_FILE_BYTES, MAX_FILES, attachment_name
from .worker import enqueue_task, retry_task_setup


MAX_REQUEST_BYTES = 4 * ((MAX_FILE_BYTES + 2) // 3) + 128 * 1024


class Attachment(BaseModel):
    name: str = Field(max_length=240)
    content: str


class TaskSubmission(BaseModel):
    description: str = Field(min_length=1, max_length=4000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=MAX_FILES)
    start: StrictBool = True


def _decode(submission: TaskSubmission) -> tuple[str, dict[str, bytes]]:
    description = submission.description.strip()
    if not description or "\x00" in description:
        raise ValueError("Enter a task description.")
    files = {}
    seen = set()
    size = 0
    for item in submission.attachments:
        name = attachment_name(item.name)
        if name.casefold() in seen:
            raise ValueError("Attachment names must be distinct.")
        try:
            content = b64decode(item.content, validate=True)
        except ValueError:
            raise ValueError("An attachment could not be decoded.") from None
        size += len(content)
        if size > MAX_FILE_BYTES:
            raise ValueError("Attachments must total 10 MiB or less.")
        seen.add(name.casefold())
        files[name] = content
    return description, files


def task_routes(store, registry, folders, host_id, require_origin, failure) -> APIRouter:
    from .postgres_runs import IdempotencyConflict
    from .postgres_task_attachments import PostgresTaskAttachmentStore

    router = APIRouter()
    task_uploads = PostgresTaskAttachmentStore(store.dsn)

    def submit(project_id: str, key: str, raw: bytearray) -> dict:
        try:
            form = TaskSubmission.model_validate_json(raw)
        except ValueError:
            raise failure(422, "invalid_task", "Enter a description and attach up to five files.") from None
        try:
            description, files = _decode(form)
        except ValueError as error:
            raise failure(422, "invalid_task", str(error)) from None
        try:
            project = registry.get_approved(project_id, folders)
        except KeyError:
            raise failure(404, "project_not_found", "Project not found") from None
        except (OSError, ValueError):
            raise failure(409, "project_unavailable", "The project is outside the approved folder or unavailable.") from None

        task_id = "task-" + sha256(key.encode()).hexdigest()[:32]
        content = [description, sorted((name, sha256(data).hexdigest()) for name, data in files.items())]
        if not form.start:
            content.append("save")
        fingerprint = sha256(json.dumps(content).encode()).hexdigest()
        try:
            project.create(description, agent=MANAGED_AGENT_ADAPTER, submission=(task_id, fingerprint))
            with project.locked_task(task_id) as task:
                if task["status"] in {"closed", "deleted"}:
                    raise failure(409, "task_archived", "This task has already been archived.")
                if not form.start:
                    if not task.get("savedWithoutRun"):
                        task_uploads.save(project_id, task_id, files)
                        project.finish_task_save(task_id)
                    return {"task_id": f"{project_id}:{task_id}", "run_id": None, "state": "saved"}
                run = store.enqueue_run(
                    f"run-{uuid4().hex}", agent_id=MANAGED_AGENT_ADAPTER,
                    project_id=project_id, task_id=task_id, host_id=host_id, instruction=description,
                    request_scope=f"owner:submit:{project_id}", idempotency_key=key, attachments=files,
                )
        except (ValueError, IdempotencyConflict):
            raise failure(409, "idempotency_conflict", "This request key has already been used with different task data.") from None
        except KeyError:
            raise failure(503, "agent_unavailable", "The Codex agent is unavailable.") from None
        return {"task_id": f"{project_id}:{task_id}", "run_id": run["run_id"], "state": run["state"]}

    @router.post("/projects/{project_id}/tasks", status_code=202, dependencies=[Depends(require_origin)])
    async def create_task(project_id: str, request: Request):
        keys = request.headers.getlist("Idempotency-Key")
        if len(keys) != 1 or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", keys[0]):
            raise failure(400, "invalid_idempotency_key", "A valid Idempotency-Key is required.")
        raw = bytearray()
        try:
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
                    raise failure(413, "attachments_too_large", "Attachments must total 10 MiB or less.")
                raw.extend(chunk)
        except ClientDisconnect:
            raise failure(400, "upload_interrupted", "The upload was interrupted.") from None
        return await to_thread(submit, project_id, keys[0], raw)

    @router.post("/tasks/{task_id}/start", status_code=202, dependencies=[Depends(require_origin)])
    def start_task(task_id: str):
        project_id, _, local_id = task_id.partition(":")
        try:
            run = enqueue_task(store, registry, folders, host_id, project_id, local_id)
        except KeyError:
            raise failure(404, "task_not_found", "Task not found.") from None
        except (OSError, ValueError):
            raise failure(409, "project_unavailable", "The project is outside the approved folder or unavailable.") from None
        except RuntimeError as error:
            raise failure(409, "task_not_ready", str(error)) from None
        return {"task_id": task_id, "run_id": run["run_id"], "state": run["state"]}

    @router.post("/tasks/{task_id}/runs/{run_id}/retry", status_code=202, dependencies=[Depends(require_origin)])
    def retry_task(task_id: str, run_id: str):
        project_id, _, local_id = task_id.partition(":")
        try:
            run = retry_task_setup(store, registry, folders, host_id, project_id, local_id, run_id)
        except KeyError:
            raise failure(404, "run_not_found", "Run not found.") from None
        except (OSError, ValueError):
            raise failure(409, "project_unavailable", "The project is outside the approved folder or unavailable.") from None
        except RuntimeError as error:
            raise failure(409, "retry_unavailable", str(error)) from None
        return {"task_id": task_id, "run_id": run["run_id"], "state": run["state"]}

    def archive(task_id: str, *, delete: bool):
        project_id, _, local_id = task_id.partition(":")
        try:
            project = registry.get(project_id)
            store.request_task_setup_stop(project_id, local_id)
            with project.locked_task(local_id):
                with store.cancel_pending_task_runs(project_id, local_id):
                    project.archive_task(local_id, delete=delete)
        except KeyError:
            raise failure(404, "task_not_found", "Task not found.") from None
        except RuntimeError as error:
            raise failure(409, "task_busy", str(error)) from None
        return Response(status_code=204)

    @router.post("/tasks/{task_id}/close", status_code=204, dependencies=[Depends(require_origin)])
    def close_task(task_id: str):
        return archive(task_id, delete=False)

    @router.post("/tasks/{task_id}/reopen", status_code=204, dependencies=[Depends(require_origin)])
    def reopen_task(task_id: str):
        project_id, _, local_id = task_id.partition(":")
        try:
            project = registry.get(project_id)
            with project.locked_task(local_id):
                project.reopen_task(local_id)
        except KeyError:
            raise failure(404, "task_not_found", "Task not found.") from None
        return Response(status_code=204)

    @router.delete("/tasks/{task_id}", status_code=204, dependencies=[Depends(require_origin)])
    def delete_task(task_id: str):
        return archive(task_id, delete=True)

    return router
