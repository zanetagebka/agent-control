"""Launch the managed runner in a local Herdr terminal and track its exit."""

import json
import re
import subprocess
from collections.abc import Callable
from time import sleep


def _request(binary: str, *args: str) -> dict:
    operation = f"Herdr Core {args[0]}"
    try:
        result = subprocess.run(
            [binary, *args], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=15, check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{operation} timed out.") from None
    if result.returncode != 0:
        raise RuntimeError(f"{operation} failed with exit code {result.returncode}.")
    try:
        response = json.loads(result.stdout)
    except ValueError:
        raise RuntimeError(f"{operation} returned invalid JSON.") from None
    if not isinstance(response, dict):
        raise RuntimeError(f"{operation} returned an unexpected response.")
    return response


def run_in_herdr(
    binary: str,
    run_id: str,
    worktree: str,
    command: list[str],
    record_terminal: Callable[[str, int], None],
) -> int:
    launched = _request(
        binary, "run", "--json", "--bg", "--no-parent",
        "--cwd", worktree, "--label", f"agc_run={run_id}", "--", *command,
    )
    address = launched.get("address")
    if not isinstance(address, str) or not re.fullmatch(r"t[0-9a-z]+", address):
        raise RuntimeError("Herdr did not return a local terminal address.")
    # The CLI's launch response is a summary. Only get returns the full record.
    terminal = _request(binary, "get", "--json", address)
    created_ms = terminal.get("created_ms")
    if type(created_ms) is not int or not 0 <= created_ms < 2**63:
        raise RuntimeError(f"Herdr terminal {address} has no valid creation time.")

    recorded = False
    while True:
        labels = terminal.get("labels")
        expected = {"address": address, "created_ms": created_ms, "argv": command, "cwd": worktree}
        mismatches = [field for field, value in expected.items() if terminal.get(field) != value]
        if not isinstance(labels, dict) or labels.get("agc_run") != run_id:
            mismatches.append("agc_run label")
        if mismatches:
            raise RuntimeError(f"Herdr terminal {address} does not match the run ({', '.join(mismatches)}).")
        if not recorded:
            record_terminal(address, created_ms)
            recorded = True
        if terminal.get("state") == "finished":
            exit_code = terminal.get("exit_code")
            if terminal.get("reason") != "exited" or type(exit_code) is not int:
                raise RuntimeError(f"Herdr terminal {address} ended without a confirmed process exit.")
            return exit_code
        if terminal.get("state") != "live" or terminal.get("reason") is not None:
            raise RuntimeError(f"Herdr terminal {address} has lost the original program.")
        sleep(1)
        terminal = _request(binary, "get", "--json", address)
