"""The optional, read-only Agent Control HTTP API."""

import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .paths import controller_home
from .projects import ProjectRegistry
from .web_sessions import OwnerSessions, SESSION_COOKIE, SESSION_SECONDS


class LoginRequest(BaseModel):
    access_code: str


def _failure(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _error_response(status: int, code: str, message: str, *, headers=None) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "request_id": f"req_{uuid4().hex}"}},
        status_code=status,
        headers=headers,
    )


def _task_view(project_id: str, task: dict) -> dict:
    return {
        "task_id": f"{project_id}:{task['id']}",
        "project_id": project_id,
        "description": task["description"],
        "status": task["status"],
        "run_id": None,
        "updated_at": task["updatedAt"],
    }


def create_app(root: str | Path, *, origin: str, access_code: str) -> FastAPI:
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or origin != f"https://{parsed.netloc}"
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("AGC_WEB_ORIGIN must be an HTTPS origin without a path")
    sessions = OwnerSessions(access_code)
    registry = ProjectRegistry(root)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[parsed.hostname], www_redirect=False)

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
        token = sessions.login(body.access_code, request.cookies.get(SESSION_COOKIE))
        if token is None:
            raise _failure(401, "invalid_access_code", "Invalid access code")
        response.set_cookie(
            SESSION_COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="strict"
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

    @protected.get("/projects/{project_id}/tasks")
    def tasks(project_id: str, status: str | None = None):
        try:
            project = registry.get(project_id)
        except KeyError:
            raise _failure(404, "project_not_found", "Project not found") from None
        return {"tasks": [
            _task_view(project_id, task)
            for task in project.list()
            if status is None or task["status"] == status
        ]}

    @protected.get("/tasks/{task_id}")
    def task_details(task_id: str):
        project_id, _, local_id = task_id.partition(":")
        if not project_id or not local_id:
            raise _failure(404, "task_not_found", "Task not found")
        try:
            task = registry.get(project_id).get(local_id)
        except (KeyError, ValueError):
            raise _failure(404, "task_not_found", "Task not found") from None
        if task["id"] != local_id:
            raise _failure(404, "task_not_found", "Task not found")
        return _task_view(project_id, task)

    api.include_router(protected)
    app.include_router(api)
    return app


def main() -> None:
    import uvicorn

    app = create_app(
        controller_home(),
        origin=os.environ.get("AGC_WEB_ORIGIN", ""),
        access_code=os.environ.get("AGC_WEB_ACCESS_CODE", ""),
    )
    uvicorn.run(app, host="127.0.0.1", port=8765, proxy_headers=False)


if __name__ == "__main__":
    main()
