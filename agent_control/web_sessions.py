"""Short-lived owner sessions for the local web process."""

import re
import secrets
from threading import Lock
from time import monotonic


SESSION_COOKIE = "__Host-agc_session"
SESSION_SECONDS = 12 * 60 * 60


class OwnerSessions:
    def __init__(self, access_code: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", access_code):
            raise ValueError("AGC_WEB_ACCESS_CODE must be a 32-byte hexadecimal access code")
        self._access_code = access_code.encode()
        self._expires: dict[str, float] = {}
        self._lock = Lock()

    def login(self, access_code: str, previous_session: str | None) -> str | None:
        if not secrets.compare_digest(access_code.encode(errors="surrogatepass"), self._access_code):
            return None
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
