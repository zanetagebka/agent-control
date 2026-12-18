"""Issue owner sessions and persist opt-in sessions on the Mac."""

import hmac
import re
import secrets
from collections import deque
from pathlib import Path
from threading import Lock
from time import monotonic, time

from .state_store import JsonStore
from .web_password import PasswordHash


SESSION_COOKIE = "__Host-agc_session"
SESSION_SECONDS = 12 * 60 * 60
REMEMBERED_SESSION_SECONDS = 30 * 24 * 60 * 60
LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 60


class LoginThrottled(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after


class RememberedSessions:
    def __init__(self, root: Path, password_hash: PasswordHash) -> None:
        self._store = JsonStore(root, "web-sessions.json", "web-sessions.lock", dict)
        self._key = password_hash.digest

    def _digest(self, token: str | None) -> str | None:
        if token is None or not re.fullmatch(r"r\.[A-Za-z0-9_-]{43}", token):
            return None
        # A password change invalidates all remembered cookies after API restart.
        return hmac.digest(self._key, token.encode("ascii"), "sha256").hex()

    def replace(self, previous: str | None, token: str | None) -> None:
        previous_digest = self._digest(previous)
        token_digest = self._digest(token)
        if previous_digest is None and token_digest is None:
            return
        with self._store.locked():
            now = time()
            sessions = {
                digest: expires for digest, expires in self._store.load().items()
                if digest != previous_digest and expires > now
            }
            if token_digest is not None:
                sessions[token_digest] = now + REMEMBERED_SESSION_SECONDS
            self._store.save(sessions)

    def valid(self, token: str) -> bool:
        digest = self._digest(token)
        return digest is not None and self._store.load().get(digest, 0) > time()


class OwnerSessions:
    def __init__(self, password_hash: PasswordHash, root: Path) -> None:
        self._password_hash = password_hash
        self._remembered = RememberedSessions(root, password_hash)
        self._expires: dict[str, float] = {}
        self._lock = Lock()
        self._login_lock = Lock()
        self._failed_logins: deque[float] = deque()

    def login(self, password: str, previous_session: str | None, *, remember: bool = False) -> str | None:
        with self._login_lock:
            now = monotonic()
            cutoff = now - LOGIN_WINDOW_SECONDS
            while self._failed_logins and self._failed_logins[0] <= cutoff:
                self._failed_logins.popleft()
            if len(self._failed_logins) >= LOGIN_ATTEMPTS:
                raise LoginThrottled(int(self._failed_logins[0] - cutoff) + 1)
            if not self._password_hash.verify(password):
                self._failed_logins.append(monotonic())
                return None
            self._failed_logins.clear()
        token = secrets.token_urlsafe(32)
        if remember:
            token = f"r.{token}"
        self._remembered.replace(previous_session, token if remember else None)
        now = monotonic()
        with self._lock:
            self._expires = {
                session: expires for session, expires in self._expires.items()
                if session != previous_session and expires > now
            }
            if not remember:
                self._expires[token] = now + SESSION_SECONDS
        return token

    def valid(self, token: str | None) -> bool:
        if token is None:
            return False
        if token.startswith("r."):
            return self._remembered.valid(token)
        with self._lock:
            return self._expires.get(token, 0) > monotonic()

    def logout(self, token: str) -> None:
        self._remembered.replace(token, None)
        with self._lock:
            self._expires.pop(token, None)
