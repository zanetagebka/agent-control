from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, TextIO

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
READ_TOOLS = frozenset({"read_file", "view_file"})
WRITE_TOOLS = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
    }
)
SEARCH_TOOLS = frozenset({"list_dir", "find_by_name", "grep_search"})


def _write(stream: TextIO, text: str) -> None:
    stream.write(text)
    stream.flush()


def _set_terminal_title(stream: TextIO, is_tty: bool, title: str) -> None:
    if is_tty:
        _write(stream, f"\033]0;{title}\007")


def _rel_path(worktree: Path, raw: Any) -> str:
    if not raw:
        return "file"
    try:
        candidate = Path(str(raw)).resolve()
        if candidate.is_relative_to(worktree):
            return str(candidate.relative_to(worktree))
    except OSError:
        pass
    return Path(str(raw)).name or str(raw)


def _shorten(text: Any, limit: int = 56) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def format_tool_step(worktree: Path, step_update: dict[str, Any]) -> str | None:
    if step_update.get("state") != "ACTIVE" or step_update.get("step_type") != "tool":
        return None
    tool_name = str(step_update.get("tool_name") or "")
    info = step_update.get("tool_info") or {}
    params = info.get("parameters") if isinstance(info, dict) else None
    params = params if isinstance(params, dict) else {}

    if tool_name in READ_TOOLS:
        return f"🔎 Reading {_rel_path(worktree, params.get('Path') or params.get('path'))}"
    if tool_name in WRITE_TOOLS:
        return f"✏️  Editing {_rel_path(worktree, params.get('Path') or params.get('path'))}"
    if tool_name == "run_command":
        cmd = params.get("CommandLine") or params.get("command") or ""
        return f"⚙️  Command: {_shorten(cmd)}"
    if tool_name in SEARCH_TOOLS:
        return "🔎 Searching files in the worktree"
    if tool_name == "update_steps":
        steps = params.get("steps")
        if isinstance(steps, list):
            active = next(
                (s.get("title") for s in steps if isinstance(s, dict) and s.get("status") == "in_progress"),
                None,
            )
            if active:
                return f"📋 Step: {_shorten(active)}"
        return None
    if tool_name:
        return f"🔧 Tool: {tool_name}"
    return None


def inject_stream_json_flag(command: list[str]) -> list[str]:
    if "--output-format" in command:
        return list(command)
    if "--" in command:
        sep = command.index("--")
        return [*command[: sep + 1], "--output-format", "stream-json", *command[sep + 1 :]]
    return [*command, "--output-format", "stream-json"]


def _render_result(stream: TextIO, payload: dict[str, Any]) -> bool:
    """Render a final agent result and return whether it represents a failure."""
    result = payload.get("result") or {}
    status = result.get("status", "SUCCESS")
    duration = result.get("duration_seconds")
    duration_text = f" ({duration:.1f}s)" if isinstance(duration, (int, float)) else ""
    if status == "SUCCESS":
        _write(stream, f"✓ Agent finished{duration_text}\n")
        response_text = str(result.get("response") or "").strip()
        if response_text:
            _write(stream, f"\n{response_text}\n\n")
        return False
    _write(stream, f"✗ Agent error ({status}): {result.get('error') or status}\n")
    return True


def run_streaming_agy(
    command: list[str],
    worktree: str | Path,
    *,
    out: TextIO | None = None,
) -> dict[str, Any]:
    stream = out or sys.stdout
    is_tty = bool(getattr(stream, "isatty", lambda: False)())
    wt_path = Path(worktree).resolve()
    full_cmd = inject_stream_json_flag(command)

    _set_terminal_title(stream, is_tty, "⏳ agc: agent working…")
    _write(stream, "⏳ Antigravity is working in the sandbox…\n")

    proc = subprocess.Popen(
        ["sh", *full_cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    events: queue.Queue[tuple[str, str | None]] = queue.Queue()

    def _pump(pipe: Any, tag: str) -> None:
        try:
            for line in pipe:
                events.put((tag, line))
        finally:
            try:
                pipe.close()
            except OSError:
                pass
            events.put((tag, None))

    threading.Thread(target=_pump, args=(proc.stdout, "out"), daemon=True).start()
    threading.Thread(target=_pump, args=(proc.stderr, "err"), daemon=True).start()

    started = time.monotonic()
    tick = 0
    closed_streams = 0
    last_step_line: str | None = None
    result_failed = False

    def _clear_spinner() -> None:
        if is_tty:
            stream.write("\r\033[K")

    try:
        while closed_streams < 2:
            try:
                tag, line = events.get(timeout=0.4)
            except queue.Empty:
                if is_tty:
                    elapsed = int(time.monotonic() - started)
                    frame = SPINNER_FRAMES[tick % len(SPINNER_FRAMES)]
                    tick += 1
                    _write(stream, f"\r   {frame} thinking / working… ({elapsed}s)")
                continue

            if line is None:
                closed_streams += 1
                continue

            stripped = line.strip()
            if not stripped:
                continue

            if tag == "err":
                _clear_spinner()
                _write(stream, f"  ! {stripped}\n")
                continue

            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                _clear_spinner()
                _write(stream, f"{stripped}\n")
                continue

            event_type = payload.get("event")
            if event_type == "step_update":
                step_msg = format_tool_step(wt_path, payload.get("step_update") or {})
                if step_msg and step_msg != last_step_line:
                    _clear_spinner()
                    _write(stream, f"  {step_msg}\n")
                    last_step_line = step_msg
            elif event_type == "result":
                _clear_spinner()
                result_failed = _render_result(stream, payload)
    except KeyboardInterrupt:
        proc.terminate()
        _clear_spinner()
        _write(stream, "✗ Interrupted by user (Ctrl+C).\n")
        raise
    finally:
        _clear_spinner()
        _set_terminal_title(stream, is_tty, "✅ agc: done")

    rc = proc.wait()
    if result_failed and rc == 0:
        rc = 1
    return {"exitCode": rc}
