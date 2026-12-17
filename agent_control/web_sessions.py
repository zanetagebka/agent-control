"""Short-lived owner sessions for the local web process."""

import secrets
from collections import deque
from threading import Lock
from time import monotonic

from .web_password import PasswordHash


SESSION_COOKIE = "__Host-agc_session"
SESSION_SECONDS = 12 * 60 * 60
LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 60


class LoginThrottled(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after


class OwnerSessions:
    def __init__(self, password_hash: PasswordHash) -> None:
        self._password_hash = password_hash
        self._expires: dict[str, float] = {}
        self._lock = Lock()
        self._login_lock = Lock()
        self._failed_logins: deque[float] = deque()

    def login(self, password: str, previous_session: str | None) -> str | None:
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
        now = monotonic()
        with self._lock:
            self._expires = {
                session: expires for session, expires in self._expires.items()
                if session != previous_session and expires > now
            }
            self._expires[token] = now + SESSION_SECONDS
        return token

    def valid(self, token: str | None) -> bool:
        with self._lock:
            return token is not None and self._expires.get(token, 0) > monotonic()

    def logout(self, token: str) -> None:
        with self._lock:
            self._expires.pop(token, None)
