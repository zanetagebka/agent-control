"""The optional Agent Control HTTP API."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, Field, StrictBool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .paths import controller_home, project_root
from .project_folders import ProjectFolders
from .projects import ProjectRegistry
from .review import format_review_api_payload
from .runners import MANAGED_AGENT_ADAPTER
from .web_agents import agent_routes
from .web_codex_login import ProjectCodexConnections, codex_login_routes
from .web_conversations import conversation_routes
from .web_events import MAX_EVENT_ID, resume_cursor, task_event_stream
from .web_password import MAX_PASSWORD_LENGTH, PasswordHash
from .web_pwa import mount_pwa
from .web_sessions import REMEMBERED_SESSION_SECONDS, SESSION_COOKIE, SESSION_SECONDS, LoginThrottled, OwnerSessions
from .web_tasks import task_routes
from .worker import can_retry_setup


class LoginRequest(BaseModel):
    password: str = Field(
        min_length=1,
        max_length=MAX_PASSWORD_LENGTH,
        validation_alias=AliasChoices("password", "access_code"),
    )
    remember: StrictBool = False


class ProjectSelection(BaseModel):
    path: str = Field(max_length=4096)


def _failure(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _error_response(status: int, code: str, message: str, *, headers=None) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "request_id": f"req_{uuid4().hex}"}},
        status_code=status,
        headers=headers,
    )


def _task_view(project_id: str, task: dict, run_id: str | None, *, can_enqueue: bool) -> dict:
    status = task["status"]
    if status == "queued" and run_id is None and task.get("savedWithoutRun"):
        status = "saved"
    review = task.get("review")
    review_version = review.get("reviewVersion") if isinstance(review, dict) else None
    return {
        "task_id": f"{project_id}:{task['id']}",
        "project_id": project_id,
        "description": task["description"],
        "status": status,
        "run_id": run_id,
        "review_version": review_version,
        "updated_at": task["updatedAt"],
        "can_manage": can_enqueue,
        "can_start": (
            can_enqueue and run_id is None and task.get("agent") == MANAGED_AGENT_ADAPTER
            and task["status"] in {"queued", "planned"}
            and ("submissionFingerprint" not in task or task.get("savedWithoutRun"))
        ),
    }


def create_app(
    root: str | Path,
    *,
    origin: str,
    password_hash: PasswordHash,
    postgres_dsn: str | None = None,
    pwa_directory: Path | None = None,
    working_folder: str | Path | None = None,
    host_id: str | None = None,
    remote_codex_sign_in: bool = False,
    preview_origin: str | None = None,
) -> FastAPI:
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or origin != f"https://{parsed.netloc}"
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("AGC_WEB_ORIGIN must be an HTTPS origin without a path")
    preview = urlsplit(preview_origin) if preview_origin else None
    if preview_origin and (
        preview.scheme != "https"
        or not preview.hostname
        or preview_origin != f"https://{preview.netloc}"
        or preview.netloc == parsed.netloc
    ):
        raise ValueError("AGC_PREVIEW_ORIGIN must be a separate HTTPS origin from AGC_WEB_ORIGIN.")
    sessions = OwnerSessions(password_hash, Path(root))
    registry = ProjectRegistry(root)
    folders = ProjectFolders(working_folder) if working_folder is not None else None
    connections = ProjectCodexConnections(Path(root)) if remote_codex_sign_in and folders is not None else None

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if connections is not None:
                await connections.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[parsed.hostname], www_redirect=False)
    runs = events = None
    can_enqueue = bool(postgres_dsn and folders is not None and host_id)
    if postgres_dsn:
        from psycopg import OperationalError

        from .postgres_events import PostgresEventStore
        from .postgres_runs import PostgresRunStore

        runs = PostgresRunStore(postgres_dsn)
        events = PostgresEventStore(postgres_dsn)

        @app.exception_handler(OperationalError)
        async def storage_unavailable(_request: Request, _error: OperationalError):
            return _error_response(503, "database_unavailable", "PostgreSQL is unavailable")

    @app.middleware("http")
    async def prevent_caching(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, error: StarletteHTTPException):
        detail = error.detail
        if isinstance(detail, dict):
            return _error_response(error.status_code, detail["code"], detail["message"], headers=error.headers)
        return _error_response(error.status_code, "http_error", str(detail), headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return _error_response(422, "invalid_request", "Invalid request")

    def require_origin(request: Request) -> None:
        if request.headers.getlist("Origin") != [origin]:
            raise _failure(403, "invalid_origin", "Request origin is not allowed")

    def require_session(request: Request) -> str:
        token = request.cookies.get(SESSION_COOKIE)
        if token is None or not sessions.valid(token):
            raise _failure(401, "session_required", "Sign in to Agent Control")
        return token

    api = APIRouter(prefix="/api/v1")
    protected = APIRouter(dependencies=[Depends(require_session)])

    @api.post("/session", dependencies=[Depends(require_origin)])
    def login(body: LoginRequest, request: Request, response: Response):
        try:
            token = sessions.login(body.password, request.cookies.get(SESSION_COOKIE), remember=body.remember)
        except LoginThrottled as error:
            raise HTTPException(
                429,
                detail={"code": "login_throttled", "message": "Too many login attempts"},
                headers={"Retry-After": str(error.retry_after)},
            ) from None
        if token is None:
            raise _failure(401, "invalid_password", "Invalid password")
        response.set_cookie(
            SESSION_COOKIE, token, max_age=REMEMBERED_SESSION_SECONDS if body.remember else SESSION_SECONDS,
            secure=True, httponly=True, samesite="strict",
        )
        return {"authenticated": True}

    @protected.get("/session")
    def session():
        return {"authenticated": True}

    @protected.delete("/session", status_code=204, dependencies=[Depends(require_origin)])
    def logout(response: Response, token: str = Depends(require_session)) -> Response:
        sessions.logout(token)
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="strict")
        response.status_code = 204
        return response

    @protected.get("/health")
    def health():
        return {"status": "ok"}

    @protected.get("/projects")
    def projects():
        entries, _ = registry.list()
        return {"projects": [
            {"project_id": project["project_id"], "name": Path(project["repository"]).name}
            for project in entries
        ]}

    if folders is not None:
        @protected.get("/project-folders")
        def project_folders(path: str = Query(default="", max_length=4096)):
            try:
                return folders.browse(path)
            except ValueError:
                raise _failure(400, "invalid_folder", "Choose a folder inside the approved working folder") from None
            except OSError:
                raise _failure(404, "folder_unavailable", "This folder is unavailable") from None

        @protected.post("/projects", dependencies=[Depends(require_origin)])
        def register_project(selection: ProjectSelection):
            try:
                checkout = folders.repository(selection.path)
            except ValueError:
                raise _failure(400, "invalid_checkout", "Choose a Git repository inside the approved working folder") from None
            except OSError:
                raise _failure(404, "folder_unavailable", "This folder is unavailable") from None
            project = registry.attach_approved(checkout)
            return {"project_id": project.project_id, "name": checkout.name}

    def get_project(project_id: str):
        try:
            return registry.get(project_id)
        except KeyError:
            raise _failure(404, "project_not_found", "Project not found") from None

    @protected.get("/projects/{project_id}/tasks")
    def tasks(project_id: str, status: str | None = None):
        project = get_project(project_id)
        stored_status = "queued" if status == "saved" else status
        selected = [task for task in project.list() if stored_status is None or task["status"] == stored_status]
        current_runs = runs.latest_task_runs(project_id, [task["id"] for task in selected]) if runs else {}
        views = [
            _task_view(project_id, task, current_runs.get(task["id"]), can_enqueue=can_enqueue)
            for task in selected
            if "submissionFingerprint" not in task or task.get("savedWithoutRun") or task["id"] in current_runs
        ]
        return {"tasks": [view for view in views if status is None or view["status"] == status]}

    def get_task(task_id: str):
        project_id, _, local_id = task_id.partition(":")
        if not project_id or not local_id:
            raise _failure(404, "task_not_found", "Task not found")
        try:
            task = registry.get(project_id).get(local_id)
        except (KeyError, ValueError):
            raise _failure(404, "task_not_found", "Task not found") from None
        if task["id"] != local_id or task["status"] == "deleted":
            raise _failure(404, "task_not_found", "Task not found")
        return project_id, task

    @protected.get("/tasks/{task_id}")
    def task_details(task_id: str):
        project_id, task = get_task(task_id)
        current_runs = runs.latest_task_runs(project_id, [task["id"]]) if runs else {}
        if "submissionFingerprint" in task and not task.get("savedWithoutRun") and task["id"] not in current_runs:
            raise _failure(404, "task_not_found", "Task not found")
        return _task_view(project_id, task, current_runs.get(task["id"]), can_enqueue=can_enqueue)

    @protected.get("/tasks/{task_id}/review")
    def task_review(task_id: str, snapshot_id: str | None = Query(default=None, max_length=64)):
        project_id, _, local_id = task_id.partition(":")
        if not project_id or not local_id:
            raise _failure(404, "task_not_found", "Task not found")
        try:
            project = registry.get_approved(project_id, folders) if folders is not None else registry.get(project_id)
        except KeyError:
            raise _failure(404, "task_not_found", "Task not found") from None
        except (OSError, ValueError):
            raise _failure(
                409,
                "project_unavailable",
                "The project is outside the approved folder or unavailable.",
            ) from None
        try:
            task = project.get(local_id)
        except (KeyError, ValueError):
            raise _failure(404, "task_not_found", "Task not found") from None
        if task["id"] != local_id or task["status"] == "deleted":
            raise _failure(404, "task_not_found", "Task not found")
        current_runs = runs.latest_task_runs(project_id, [task["id"]]) if runs else {}
        if "submissionFingerprint" in task and not task.get("savedWithoutRun") and task["id"] not in current_runs:
            raise _failure(404, "task_not_found", "Task not found")
        try:
            inspected = project.inspect_review(task["id"], snapshot_id=snapshot_id)
        except KeyError:
            raise _failure(404, "review_not_found", "Review snapshot not found") from None
        if inspected is None:
            raise _failure(404, "review_not_found", "No review snapshot is available for this task yet")
        return format_review_api_payload(project_id, task["id"], inspected["snapshot"], inspected["evaluation"])

    @protected.get("/runs/{run_id}")
    def run_details(run_id: str):
        if runs is None:
            raise _failure(503, "database_unavailable", "PostgreSQL is unavailable")
        run = runs.get_run(run_id)
        if run is None or run["state"] is None:
            raise _failure(404, "run_not_found", "Run not found")
        project_id, task_id = run["project_id"], run["task_id"]
        try:
            task = registry.get(project_id).get(task_id)
        except (KeyError, ValueError):
            raise _failure(404, "run_not_found", "Run not found") from None
        if task["id"] != task_id or task["status"] == "deleted":
            raise _failure(404, "run_not_found", "Run not found")
        is_current = runs.latest_task_runs(project_id, [task_id]).get(task_id) == run_id
        return {
            "run_id": run_id,
            "project_id": project_id,
            "task_id": f"{project_id}:{task_id}",
            "agent_id": run["agent_id"],
            "state": run["state"],
            "reply": events.last_agent_reply(run_id) if run["state"] == "finished" else None,
            "is_current": is_current,
            "can_retry": can_enqueue and is_current and can_retry_setup(task, run),
        }

    def event_page(project_id: str, after: int, limit: int, *, local_task_id: str | None = None):
        if events is None:
            raise _failure(503, "database_unavailable", "PostgreSQL is unavailable")
        page = events.read_after(after, project_id=project_id, task_id=local_task_id, limit=limit)
        return {
            "events": [
                {
                    **event,
                    "event_cursor": str(event["event_id"]),
                    "task_id": f"{project_id}:{event['task_id']}" if event["task_id"] is not None else None,
                }
                for event in page
            ],
            "next_event_id": page[-1]["event_id"] if page else after,
        }

    @protected.get("/projects/{project_id}/events")
    def project_events(
        project_id: str,
        after: int = Query(default=0, ge=0, le=2**63 - 1),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        get_project(project_id)
        return event_page(project_id, after, limit)

    @protected.get("/tasks/{task_id}/events")
    def task_events(
        task_id: str,
        after: int = Query(default=0, ge=0, le=2**63 - 1),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        project_id, task = get_task(task_id)
        return event_page(project_id, after, limit, local_task_id=task["id"])

    @protected.get("/tasks/{task_id}/events/stream")
    def stream_task_events(
        task_id: str,
        request: Request,
        after: int = Query(default=0, ge=0, le=MAX_EVENT_ID),
        token: str = Depends(require_session),
    ):
        project_id, task = get_task(task_id)
        if events is None:
            raise _failure(503, "database_unavailable", "PostgreSQL is unavailable")
        try:
            cursor = resume_cursor(after, request.headers.getlist("Last-Event-ID"))
        except ValueError:
            raise _failure(400, "invalid_event_cursor", "Invalid event cursor") from None

        def read_page(last_id: int) -> list[dict] | None:
            if not sessions.valid(token):
                return None
            try:
                return event_page(project_id, last_id, 100, local_task_id=task["id"])["events"]
            except OperationalError:
                # Once the response has started, close it so the browser reconnects.
                return None

        return task_event_stream(read_page, cursor)

    protected.include_router(agent_routes(postgres_dsn, require_origin, _failure))
    if connections is not None:
        protected.include_router(codex_login_routes(
            connections, registry, folders, require_session, require_origin, _failure,
        ))
    if runs is not None and folders is not None and host_id:
        protected.include_router(task_routes(runs, registry, folders, host_id, require_origin, _failure))
        protected.include_router(conversation_routes(
            runs, registry, folders, host_id, require_origin, _failure, preview_origin=preview_origin,
        ))
    api.include_router(protected)
    app.include_router(api)
    if pwa_directory is not None:
        mount_pwa(app, pwa_directory)
    return app


def main() -> None:
    import uvicorn

    from .postgres import PostgresStore

    dsn = os.environ.get("AGC_POSTGRES_DSN")
    if not dsn:
        raise SystemExit("Set AGC_POSTGRES_DSN to the Agent Control PostgreSQL database.")
    working_folder = os.environ.get("ENV_WORKING_FOLDER")
    if not working_folder:
        raise SystemExit("Set ENV_WORKING_FOLDER to the approved project directory.")
    root = controller_home()
    try:
        password_hash = PasswordHash.load(root)
    except FileNotFoundError:
        raise SystemExit("Set the owner password with python3 -m agent_control.web_password.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
    pwa = project_root() / "web" / "dist"
    try:
        app = create_app(
            root,
            origin=os.environ.get("AGC_WEB_ORIGIN", ""),
            password_hash=password_hash,
            postgres_dsn=dsn,
            pwa_directory=pwa if (pwa / "index.html").is_file() else None,
            working_folder=working_folder,
            host_id=os.environ.get("AGC_HOST_ID"),
            remote_codex_sign_in=os.environ.get("AGC_REMOTE_CODEX_SIGN_IN") == "1",
            preview_origin=os.environ.get("AGC_PREVIEW_ORIGIN"),
        )
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    PostgresStore(dsn).migrate()
    uvicorn.run(app, host="127.0.0.1", port=8765, proxy_headers=False)


if __name__ == "__main__":
    main()
