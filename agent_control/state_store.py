"""Store local controller state and coordinate writes across processes."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .paths import ensure_inside

STATE_FILE = "state.json"
STATE_LOCK_FILE = "state.lock"
RUNS_DIR = "runs"


class JsonStore:
    def __init__(
        self, root: str | Path, filename: str, lockfile: str, initial_state: Callable[[], dict[str, Any]]
    ) -> None:
        self.root = Path(root).resolve()
        self.state_path = ensure_inside(self.root, filename)
        self.state_lock_path = ensure_inside(self.root, lockfile)
        self._initial_state = initial_state
        self._lock_context = threading.local()

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            with self._lock():
                if not self.state_path.exists():
                    self.save(self._initial_state())

    @contextmanager
    def _lock(self) -> Iterator[None]:
        # A controller operation may call another locked operation on the same thread.
        if getattr(self._lock_context, "held", False):
            yield
            return
        with self.state_lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self._lock_context.held = True
            try:
                yield
            finally:
                self._lock_context.held = False

    def load(self) -> dict[str, Any]:
        self.init()
        return self._read_state()

    def _read_state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, state: dict[str, Any]) -> None:
        contents = f"{json.dumps(state, indent=2, ensure_ascii=False)}\n"
        temp = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.state_path.parent, prefix=".state-", delete=False
        )
        try:
            with temp:
                temp.write(contents)
            os.replace(temp.name, self.state_path)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Keep a read, its dependent operations, and any writes under the same lock."""
        self.init()
        with self._lock():
            yield


class StateStore(JsonStore):
    def __init__(self, root: str | Path) -> None:
        super().__init__(
            root, STATE_FILE, STATE_LOCK_FILE,
            lambda: {"version": 4, "nextSequence": 1, "repository": None, "activeTaskId": None, "tasks": []},
        )

    def init(self) -> None:
        ensure_inside(self.root, RUNS_DIR).mkdir(parents=True, exist_ok=True)
        super().init()

    def append_log(self, task_id: str, line: str) -> None:
        log_path = ensure_inside(self.root, RUNS_DIR, f"{task_id}.log")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{line}\n")
