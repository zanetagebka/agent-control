"""Private credentials for the phone-controlled Codex worker."""

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .paths import ensure_inside


AUTH_FILE = "auth.json"
_MAX_AUTH_BYTES = 256 * 1024


def _read_auth(path: Path) -> tuple[bytes, dict] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as file:
        metadata = os.fstat(file.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
            raise RuntimeError("The Codex credential file is not private.")
        data = file.read(_MAX_AUTH_BYTES + 1)
    if len(data) > _MAX_AUTH_BYTES:
        raise RuntimeError("The Codex credential file is invalid.")
    try:
        document = json.loads(data)
    except (ValueError, UnicodeError):
        raise RuntimeError("The Codex credential file is invalid.") from None
    tokens = document.get("tokens") if isinstance(document, dict) else None
    if (
        not isinstance(tokens, dict) or document.get("auth_mode") != "chatgpt"
        or not all(isinstance(tokens.get(key), str) and tokens[key] for key in ("access_token", "refresh_token"))
    ):
        raise RuntimeError("Agent Control requires a managed ChatGPT sign-in.")
    return data, tokens


def _write_auth(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".auth-", delete=False) as file:
        pending = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


class CodexCredentials:
    def __init__(self, root: Path, project_id: str) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", project_id):
            raise ValueError("Invalid project ID.")
        self.parent = ensure_inside(root, "codex-connections")
        self.root = ensure_inside(self.parent, project_id)

    def has_sign_in(self) -> bool:
        try:
            return _read_auth(self.root / AUTH_FILE) is not None
        except (OSError, RuntimeError):
            return False

    def ready_for_run(self) -> bool:
        if not (self.root / AUTH_FILE).is_file():
            return False
        try:
            with self.lease():
                return self.has_sign_in()
        except BlockingIOError:
            return False

    @contextmanager
    def lease(self):
        self.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise RuntimeError("The Codex connection directory must be private.")
        with (self.root / "connection.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def save_sign_in(self, source: Path) -> None:
        auth = _read_auth(source / AUTH_FILE)
        if auth is None:
            raise RuntimeError("Codex did not save its sign-in.")
        _write_auth(self.root / AUTH_FILE, auth[0])

    @contextmanager
    def run_home(self):
        """Use a temporary Codex home while holding the credential lease."""
        auth = _read_auth(self.root / AUTH_FILE)
        if auth is None:
            raise RuntimeError("Connect Codex from the Agents tab.")
        original, original_tokens = auth
        with TemporaryDirectory(prefix="agc-codex-run-") as directory:
            home = Path(directory).resolve()
            _write_auth(home / AUTH_FILE, original)
            (home / "sessions").mkdir()
            try:
                yield home
            finally:
                updated = _read_auth(home / AUTH_FILE)
                if updated is not None and updated[0] != original:
                    old_account = original_tokens.get("account_id")
                    if not old_account or updated[1].get("account_id") != old_account:
                        raise RuntimeError("The run's Codex credentials changed account.")
                    _write_auth(self.root / AUTH_FILE, updated[0])
