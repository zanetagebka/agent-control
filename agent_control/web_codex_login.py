"""Connect the worker's Codex account from an authenticated phone session."""

import asyncio
import json
import os
import re
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, StrictBool

from .codex_credentials import CodexCredentials


DEVICE_URL = "https://auth.openai.com/codex/device"


async def _send(process, message: dict) -> None:
    process.stdin.write(json.dumps(message).encode() + b"\n")
    await process.stdin.drain()


async def _receive(process, matches):
    while line := await process.stdout.readline():
        event = json.loads(line)
        if isinstance(event, dict) and matches(event):
            return event
    raise RuntimeError("The Codex sign-in process ended.")


async def _rpc(process, request_id: int, method: str, params: dict) -> dict:
    await _send(process, {"id": request_id, "method": method, "params": params})
    response = await asyncio.wait_for(_receive(process, lambda event: event.get("id") == request_id), 15)
    if "error" in response or not isinstance(response.get("result"), dict):
        raise RuntimeError("Codex could not start device sign-in. Check that device sign-in is enabled for your account.")
    return response["result"]


class CodexDeviceLogin:
    def __init__(self, credentials: CodexCredentials, binary: str = "codex") -> None:
        self.credentials = credentials
        self.binary = binary
        self._task: asyncio.Task | None = None
        self._owner: str | None = None
        self._ready: asyncio.Event | None = None
        self._code: str | None = None
        self._error: str | None = None

    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    async def status(self, owner: str) -> dict:
        if self.active():
            return {
                "status": "connecting",
                "challenge": {"url": DEVICE_URL, "code": self._code} if self._owner == owner and self._code else None,
            }
        saved = await asyncio.to_thread(self.credentials.has_sign_in)
        return {
            "status": "connected" if saved else "sign_in_required",
            "error": self._error if self._owner == owner else None,
        }

    async def start(self, owner: str) -> dict:
        if self.active() and self._owner != owner:
            raise RuntimeError("A sign-in is already open in another session.")
        if not self.active():
            self._owner = owner
            self._ready = asyncio.Event()
            self._code = None
            self._error = None
            self._task = asyncio.create_task(self._login())
        await self._ready.wait()
        return await self.status(owner)

    async def cancel(self, owner: str | None = None) -> None:
        if self.active() and (owner is None or owner == self._owner):
            task = self._task
            ready = self._ready
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if self._task is task:
                self._code = None
            ready.set()

    async def _login(self) -> None:
        try:
            with self.credentials.lease(), TemporaryDirectory(prefix="agc-codex-login-") as directory:
                await self._device_flow(Path(directory))
        except BlockingIOError:
            self._error = "The worker is using Codex. Try reconnecting after the current run."
        except TimeoutError:
            self._error = "Codex sign-in timed out. Start a new connection."
        except FileNotFoundError:
            self._error = "The Codex CLI is unavailable on the Mac."
        except RuntimeError as error:
            self._error = str(error)
        except (OSError, ValueError):
            self._error = "Codex sign-in could not be completed."
        finally:
            self._code = None
            self._ready.set()

    async def _device_flow(self, home: Path) -> None:
        env = {
            key: value for key, value in os.environ.items()
            if key not in {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"}
        }
        env["CODEX_HOME"] = str(home)
        process = await asyncio.create_subprocess_exec(
            self.binary, "app-server", "--listen", "stdio://", "-c", 'cli_auth_credentials_store="file"',
            cwd=home, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await _rpc(process, 1, "initialize", {
                "clientInfo": {"name": "agent_control", "title": "Agent Control", "version": "0.3.0"},
                "capabilities": {"experimentalApi": True},
            })
            await _send(process, {"method": "initialized"})
            challenge = await _rpc(process, 2, "account/login/start", {"type": "chatgptDeviceCode"})
            login_id = challenge.get("loginId")
            code = challenge.get("userCode")
            if (
                challenge.get("type") != "chatgptDeviceCode" or challenge.get("verificationUrl") != DEVICE_URL
                or not isinstance(login_id, str)
                or not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9-]{4,24}", code)
            ):
                raise RuntimeError("Codex returned an invalid device sign-in challenge.")
            self._code = code
            self._ready.set()
            event = await asyncio.wait_for(_receive(
                process, lambda item: item.get("method") == "account/login/completed"
                and (item.get("params") or {}).get("loginId") == login_id,
            ), 600)
            if event["params"].get("success") is not True:
                raise RuntimeError("Codex sign-in did not finish. You can try again.")
            self.credentials.save_sign_in(home)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()


class PrivateConnection(BaseModel):
    private_project: StrictBool


class ProjectCodexConnections:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._logins: dict[str, CodexDeviceLogin] = {}

    def get(self, project_id: str) -> CodexDeviceLogin:
        if project_id not in self._logins:
            self._logins[project_id] = CodexDeviceLogin(CodexCredentials(self.root, project_id))
        return self._logins[project_id]

    async def close(self) -> None:
        await asyncio.gather(*(login.cancel() for login in self._logins.values()))


def codex_login_routes(connections, registry, folders, require_session, require_origin, failure) -> APIRouter:
    router = APIRouter()

    async def for_project(project_id: str) -> CodexDeviceLogin:
        try:
            await asyncio.to_thread(registry.get_approved, project_id, folders)
        except KeyError:
            raise failure(404, "project_not_found", "Project not found.") from None
        except (OSError, ValueError):
            raise failure(409, "project_unavailable", "This project is outside the approved folder or unavailable.") from None
        return connections.get(project_id)

    @router.get("/projects/{project_id}/codex-connection")
    async def connection(login: CodexDeviceLogin = Depends(for_project), owner: str = Depends(require_session)):
        return await login.status(owner)

    @router.post("/projects/{project_id}/codex-connection", dependencies=[Depends(require_origin)])
    async def connect(
        body: PrivateConnection, login: CodexDeviceLogin = Depends(for_project), owner: str = Depends(require_session)
    ):
        if not body.private_project:
            raise failure(422, "private_project_required", "Confirm that this is a trusted private repository.")
        try:
            return await login.start(owner)
        except RuntimeError as error:
            raise failure(409, "codex_connection_busy", str(error)) from None

    @router.delete("/projects/{project_id}/codex-connection", status_code=204, dependencies=[Depends(require_origin)])
    async def cancel(login: CodexDeviceLogin = Depends(for_project), owner: str = Depends(require_session)):
        await login.cancel(owner)
        return Response(status_code=204)

    return router
