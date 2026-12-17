"""Set and verify the owner password without storing it in plaintext."""

import hashlib
import re
import secrets
import sys
from dataclasses import dataclass
from getpass import getpass
from os import fstat
from pathlib import Path
from tempfile import NamedTemporaryFile

from .paths import controller_home


PASSWORD_FILE = "web-password.hash"
MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8", errors="surrogatepass"),
        salt=salt,
        n=2**16,
        r=8,
        p=2,
        maxmem=128 * 1024 * 1024,
        dklen=32,
    )


@dataclass(frozen=True)
class PasswordHash:
    salt: bytes
    digest: bytes

    @classmethod
    def from_password(cls, password: str) -> "PasswordHash":
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise ValueError(f"The password must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters.")
        salt = secrets.token_bytes(16)
        return cls(salt, _derive(password, salt))

    @classmethod
    def load(cls, root: Path) -> "PasswordHash":
        with (root / PASSWORD_FILE).open(encoding="ascii") as stored:
            if fstat(stored.fileno()).st_mode & 0o077:
                raise ValueError(f"{PASSWORD_FILE} must be readable only by its owner.")
            record = stored.read(160)
        match = re.fullmatch(r"scrypt-v1\$([0-9a-f]{32})\$([0-9a-f]{64})\n", record)
        if match is None:
            raise ValueError(f"{PASSWORD_FILE} contains an invalid password hash.")
        return cls(bytes.fromhex(match[1]), bytes.fromhex(match[2]))

    def save(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=root, prefix=".web-password-", delete=False, encoding="ascii") as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(f"scrypt-v1${self.salt.hex()}${self.digest.hex()}\n")
                temporary.close()
                path.replace(root / PASSWORD_FILE)
            finally:
                path.unlink(missing_ok=True)

    def verify(self, password: str) -> bool:
        return len(password) <= MAX_PASSWORD_LENGTH and secrets.compare_digest(_derive(password, self.salt), self.digest)


def main() -> None:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit("Set the password in an interactive terminal.")
    password = getpass("Agent Control password: ")
    if password != getpass("Confirm password: "):
        raise SystemExit("The passwords must match.")
    try:
        PasswordHash.from_password(password).save(controller_home())
    except ValueError as error:
        raise SystemExit(str(error)) from None
    print("Password saved. Restart the API to apply it.")


if __name__ == "__main__":
    main()
