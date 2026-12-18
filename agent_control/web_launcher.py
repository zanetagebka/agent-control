"""Run the web app, PostgreSQL, and private Tailscale Serve in one terminal."""

import argparse
import fcntl
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .paths import controller_home, project_root
from .project_folders import ProjectFolders
from .web_password import PASSWORD_FILE
from .web_postgres import local_postgres


BACKEND_PORT = 8765
BACKEND_TARGET = f"http://127.0.0.1:{BACKEND_PORT}"
PREVIEW_TARGET = "http://127.0.0.1:4173"


def _tailscale_json(*args: str) -> dict:
    output = subprocess.check_output(["tailscale", *args, "--json"], text=True, timeout=5)
    try:
        value = json.loads(output)
    except ValueError:
        if "Failed to load preferences" in output:
            raise RuntimeError("The Tailscale CLI could not load its preferences. Run this command from Terminal on the Mac.") from None
        raise RuntimeError("Tailscale did not return status. Start Tailscale and connect this Mac.") from None
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RuntimeError("Tailscale returned an unexpected status format.")
    return value


def _origin(configured: str | None) -> tuple[str, str, int]:
    status = _tailscale_json("status")
    hostname = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if status.get("BackendState") != "Running" or not hostname:
        raise RuntimeError("Connect this Mac to Tailscale before starting Agent Control.")
    origin = configured or f"https://{hostname}"
    parsed = urlsplit(origin)
    if parsed.hostname != hostname or origin != f"https://{parsed.netloc}" or parsed.username is not None:
        raise RuntimeError("AGC_WEB_ORIGIN must be the HTTPS origin for this Mac's Tailscale hostname.")
    return origin, hostname, parsed.port or 443


def _preview_port(configured: str | None, hostname: str, panel_port: int) -> int | None:
    if not configured:
        return None
    parsed = urlsplit(configured)
    if (
        parsed.scheme != "https"
        or configured != f"https://{parsed.netloc}"
    ):
        raise RuntimeError("AGC_PREVIEW_ORIGIN must be an HTTPS origin without a path.")
    if parsed.hostname != hostname:
        return None
    if (parsed.port or 443) == panel_port:
        raise RuntimeError("AGC_PREVIEW_ORIGIN must use a different HTTPS port from the panel.")
    return parsed.port or 443


def _panel_is_served(config: dict, hostname: str, port: int, preview_port: int | None = None) -> bool:
    """Reuse the panel route and reject conflicting routes or Funnel."""
    host_port = f"{hostname}:{port}"
    panels = 0
    for item in (config, *(config.get("Foreground") or {}).values()):
        if any(active and name.startswith(f"{hostname}:") for name, active in (item.get("AllowFunnel") or {}).items()):
            raise RuntimeError("This Tailscale hostname has Funnel enabled. Use a private hostname for Agent Control.")
        tcp = (item.get("TCP") or {}).get(str(port))
        preview_tcp = (item.get("TCP") or {}).get(str(preview_port)) if preview_port else None
        web = item.get("Web") or {}
        for name, site in web.items():
            if not name.startswith(f"{hostname}:"):
                continue
            handlers = site.get("Handlers") or {}
            if preview_port and name == f"{hostname}:{preview_port}":
                if (
                    set(handlers) != {"/"}
                    or handlers["/"].get("Proxy") != PREVIEW_TARGET
                    or not preview_tcp
                    or preview_tcp.get("HTTPS") is not True
                ):
                    raise RuntimeError(
                        "The configured preview route must proxy HTTPS to http://127.0.0.1:4173."
                    )
                continue
            if (
                name != host_port
                or set(handlers) != {"/"}
                or handlers["/"].get("Proxy") != BACKEND_TARGET
                or not tcp
                or tcp.get("HTTPS") is not True
            ):
                raise RuntimeError("This Tailscale hostname already serves another app or preview. Reserve it for the panel first.")
            panels += 1
        if tcp is not None and host_port not in web:
            raise RuntimeError(f"Tailscale port {port} is already in use.")
        if preview_tcp is not None and f"{hostname}:{preview_port}" not in web:
            raise RuntimeError(f"Tailscale preview port {preview_port} is already in use.")
    if panels > 1:
        raise RuntimeError("Multiple Tailscale routes match the panel.")
    return panels == 1


def _preview_is_served(config: dict, hostname: str, port: int) -> bool:
    host_port = f"{hostname}:{port}"
    routes = 0
    for item in (config, *(config.get("Foreground") or {}).values()):
        tcp = (item.get("TCP") or {}).get(str(port))
        site = (item.get("Web") or {}).get(host_port)
        if site is None:
            if tcp is not None:
                raise RuntimeError(f"Tailscale preview port {port} is already in use.")
            continue
        handlers = site.get("Handlers") or {}
        if (
            set(handlers) != {"/"}
            or handlers["/"].get("Proxy") != PREVIEW_TARGET
            or not tcp
            or tcp.get("HTTPS") is not True
        ):
            raise RuntimeError(f"Tailscale preview port {port} must proxy to {PREVIEW_TARGET}.")
        routes += 1
    if routes > 1:
        raise RuntimeError("Multiple Tailscale routes match the preview.")
    return routes == 1


def _build_frontend(root: Path) -> None:
    web = root / "web"
    if not (web / "node_modules" / ".bin" / "vue-tsc").is_file():
        subprocess.run(["npm", "ci"], cwd=web, check=True)
    subprocess.run(["npm", "run", "build"], cwd=web, check=True)


def _web_python(root: Path) -> Path:
    environment = root / ".venv"
    python = environment / "bin" / "python"
    if not python.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
    packages = subprocess.run(
        [python, "-c", "import fastapi, psycopg, uvicorn; from pydantic import AliasChoices"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if packages.returncode:
        subprocess.run(
            [python, "-m", "pip", "install", "-e", ".[web]", "psycopg[binary]>=3.1,<4"],
            cwd=root,
            check=True,
        )
    return python


@contextmanager
def _process(command, *, signal_group=False, **kwargs):
    child = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        yield child
    finally:
        if child.poll() is None:
            send_signal = (lambda sig: os.killpg(child.pid, sig)) if signal_group else child.send_signal
            try:
                send_signal(signal.SIGINT)
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                send_signal(signal.SIGKILL)
                child.wait()
            except ProcessLookupError:
                child.wait()


def _wait_for(check, child: subprocess.Popen, service: str, timeout: int = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f"{service} exited before it was ready.")
        if check():
            return
        time.sleep(0.25)
    raise RuntimeError(f"{service} was not ready after {timeout} seconds.")


def _api_health(host: str) -> int | None:
    connection = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=1)
    try:
        connection.request("GET", "/api/v1/health", headers={"Host": host})
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _launch(root: Path, state: Path, working_folder: Path) -> int:
    origin, hostname, port = _origin(os.environ.get("AGC_WEB_ORIGIN"))
    preview_port = _preview_port(os.environ.get("AGC_PREVIEW_ORIGIN"), hostname, port)
    _panel_is_served(_tailscale_json("serve", "status"), hostname, port, preview_port)
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", BACKEND_PORT)) == 0:
            raise RuntimeError(f"Local port {BACKEND_PORT} is occupied. Stop the old API before using this launcher.")
    python = _web_python(root)
    if not (state / PASSWORD_FILE).exists():
        subprocess.run([python, "-m", "agent_control.web_password"], cwd=root, check=True)
    _build_frontend(root)

    with ExitStack() as stack:
        dsn = os.environ.get("AGC_POSTGRES_DSN") or stack.enter_context(local_postgres(state))
        environment = {
            **os.environ,
            "AGENT_CONTROL_HOME": str(state),
            "AGC_WEB_ORIGIN": origin,
            "AGC_POSTGRES_DSN": dsn,
            "AGC_HOST_ID": os.environ.get("AGC_HOST_ID") or hostname,
            "AGC_REMOTE_CODEX_SIGN_IN": "1",
            "ENV_WORKING_FOLDER": str(working_folder),
        }
        api = stack.enter_context(_process(
            [python, "-m", "agent_control.web"],
            cwd=root, env=environment,
        ))
        _wait_for(lambda: _api_health(hostname) == 401, api, "Agent Control API")
        worker_command = [python, "-m", "agent_control.worker", "work"]
        if herdr := os.environ.get("AGC_HERDR_CORE"):
            worker_command.extend(["--herdr", herdr])
        worker = stack.enter_context(_process(worker_command, cwd=root, env=environment, signal_group=True))
        # Check again after building, in case another service was configured meanwhile.
        already_served = _panel_is_served(_tailscale_json("serve", "status"), hostname, port, preview_port)
        serve = None
        if not already_served:
            serve = stack.enter_context(_process(["tailscale", "serve", f"--https={port}", BACKEND_TARGET]))
            _wait_for(
                lambda: _panel_is_served(_tailscale_json("serve", "status"), hostname, port),
                serve, "Tailscale Serve", timeout=60,
            )
        if preview_port and not _preview_is_served(_tailscale_json("serve", "status"), hostname, preview_port):
            preview = stack.enter_context(_process(
                ["tailscale", "serve", f"--https={preview_port}", PREVIEW_TARGET],
            ))
            _wait_for(
                lambda: _preview_is_served(_tailscale_json("serve", "status"), hostname, preview_port),
                preview, "Tailscale preview Serve", timeout=60,
            )
        print(f"Agent Control is available at {origin}/\nPress Ctrl+C to stop.", flush=True)
        while api.poll() is None and worker.poll() is None and (serve is None or serve.poll() is None):
            time.sleep(0.25)
        if api.returncode is not None:
            raise RuntimeError(f"Agent Control API stopped with status {api.returncode}.")
        if worker.returncode is not None:
            raise RuntimeError(f"Agent Control worker stopped with status {worker.returncode}.")
        raise RuntimeError(f"Tailscale Serve stopped with status {serve.returncode}.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        configured_folder = os.environ.get("ENV_WORKING_FOLDER")
        if not configured_folder:
            raise RuntimeError("Set ENV_WORKING_FOLDER to the approved project directory.")
        working_folder = ProjectFolders(configured_folder).root
        state = controller_home()
        state.mkdir(parents=True, exist_ok=True)
        with (state / "web-launch.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Agent Control is already starting or running for this state directory.") from None
            return _launch(project_root(), state, working_folder)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Could not start Agent Control: {error}", file=sys.stderr)
        return 1
