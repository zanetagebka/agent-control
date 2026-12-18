"""Manage the launcher-owned PostgreSQL cluster."""

import os
import pwd
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode


def _postgres_bin() -> Path:
    candidates = [Path("/Applications/Postgres.app/Contents/Versions/latest/bin")]
    if pg_ctl := shutil.which("pg_ctl"):
        candidates.insert(0, Path(pg_ctl).resolve().parent)
    for candidate in candidates:
        if all(os.access(candidate / name, os.X_OK) for name in ("initdb", "pg_ctl", "postgres")):
            return candidate
    raise RuntimeError("Install the PostgreSQL server tools or set AGC_POSTGRES_DSN to an existing database.")


@contextmanager
def local_postgres(state: Path):
    bin_dir = _postgres_bin()
    data = state / "web-postgres"
    if not (data / "PG_VERSION").is_file():
        subprocess.run(
            [bin_dir / "initdb", "-D", data, "--auth-local=peer", "--auth-host=reject", "--encoding=UTF8", "--no-locale"],
            check=True,
        )
    control = [bin_dir / "pg_ctl", "-D", data]
    status = subprocess.run([*control, "status"], stdout=subprocess.DEVNULL).returncode
    if status != 3:
        raise RuntimeError(f"Expected a stopped PostgreSQL cluster at {data}. pg_ctl status returned {status}.")

    with TemporaryDirectory(prefix="agc-pg-", dir="/tmp") as socket_dir:
        try:
            subprocess.run(
                [
                    *control, "-l", data / "server.log", "-w", "-t", "25", "-o",
                    f"-c listen_addresses= -k {socket_dir} -p 5432 -c unix_socket_permissions=0700",
                    "start",
                ],
                check=True,
            )
            options = urlencode({
                "host": socket_dir,
                "port": 5432,
                "user": pwd.getpwuid(os.geteuid()).pw_name,
                "dbname": "postgres",
                "connect_timeout": 3,
            })
            yield f"postgresql:///?{options}"
        finally:
            status = subprocess.run([*control, "status"], stdout=subprocess.DEVNULL).returncode
            if status != 3:
                stop = subprocess.run([*control, "-w", "-t", "10", "-m", "fast", "stop"])
                if stop.returncode:
                    print(f"Could not stop PostgreSQL at {data}. Check {data / 'server.log'}.", file=sys.stderr)
