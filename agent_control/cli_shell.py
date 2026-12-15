"""Run the interactive agc shell pinned to a single project."""

from __future__ import annotations

import os
import shlex
import sys
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TextIO

from .cli_commands import execute_command
from .cli_parser import build_parser
from .controller import Controller

SHELL_ALLOWED_COMMANDS = (
    "do",
    "fix",
    "chat",
    "preview",
    "diff",
    "ok",
    "drop",
    "status",
    "tasks",
    "show",
    "switch",
    "use",
    "sync",
    "rebase",
    "agent",
    "setup",
    "clean",
    "help",
    "pwd",
    "clear",
    "exit",
    "quit",
)


def tokenize_shell_line(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped:
        return []
    try:
        tokens = shlex.split(stripped)
    except ValueError:
        tokens = stripped.split()
    if tokens[:1] == ["agc"]:
        tokens = tokens[1:] or ["help"]
    return tokens


def print_shell_help(repo_path: str, *, out: TextIO | None = None) -> None:
    stream = out or sys.stdout
    print(f"🔒 agc shell (locked project: {repo_path})", file=stream)
    print("  do <description>   New isolated worktree + preview", file=stream)
    print("  fix <notes>        Update the active task + refresh preview", file=stream)
    print("  chat [description] Interactive agent chat in a worktree", file=stream)
    print("  preview            Switch preview to 127.0.0.1:4173", file=stream)
    print("  diff               Show changes against main", file=stream)
    print("  ok                 Offline test w Dockerze + fast-forward merge do main", file=stream)
    print("  drop               Discard active task (main untouched)", file=stream)
    print("  tasks              List tasks with short descriptions", file=stream)
    print("  show [id]          Show task details (e.g. show 8)", file=stream)
    print("  switch <id>        Switch active worktree (alias: use)", file=stream)
    print("  sync [id]          Rebase onto the latest main (--resolve on conflict)", file=stream)
    print("  agent [agy|codex]  Show or change the active task agent", file=stream)
    print("  setup [path]       Detect and configure this project's test and preview", file=stream)
    print("  clean              Remove old worktrees and Docker containers", file=stream)
    print("  status             Status projektu i aktywnego zadania", file=stream)
    print("  pwd                Show locked project folder", file=stream)
    print("  clear              Clear screen", file=stream)
    print("  exit               Close pane (disabled with --keep-open)", file=stream)


def format_shell_prompt(controller: Controller, repo_name: str) -> str:
    active = controller.current_active_task()
    if active:
        return f"agc:{repo_name} [{active['id']}]> "
    return f"agc:{repo_name}> "


def resolve_locked_repo(controller: Controller, repo_arg: str | None = None) -> str:
    state = controller.load()
    requested = repo_arg or os.environ.get("AGC_SHELL_REPO")
    if requested:
        candidate = str(Path(requested).resolve())
        current = state.get("repository")
        if current and Path(current).resolve() == Path(candidate):
            locked = str(Path(current).resolve())
        else:
            locked = controller.attach_repository(candidate)
    else:
        locked = state.get("repository")
        if not locked:
            raise RuntimeError(
                "No repository attached. Run 'agc repo /absolute/path/to/project' on your Mac first."
            )
    repo_dir = Path(locked).resolve()
    if not repo_dir.is_dir():
        raise RuntimeError(f"Attached repository directory does not exist: {repo_dir}")
    return str(repo_dir)


def run_locked_shell(
    controller: Controller,
    *,
    repo: str | None = None,
    keep_open: bool = False,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    locked_repo = resolve_locked_repo(controller, repo)
    repo_name = Path(locked_repo).name
    out = stdout or sys.stdout
    keep_alive = keep_open or os.environ.get("AGC_SHELL_KEEP_OPEN") == "1"

    if stdin is None and sys.stdin.isatty():
        try:
            import readline  # noqa: F401
        except ImportError:
            pass

    parser = build_parser()
    saved_cwd = Path.cwd()
    allowed_help_topics = {
        "do",
        "fix",
        "chat",
        "preview",
        "diff",
        "ok",
        "drop",
        "tasks",
        "show",
        "switch",
        "use",
        "sync",
        "rebase",
        "agent",
        "setup",
        "clean",
        "status",
    }

    try:
        os.chdir(locked_repo)
        print(f"🔒 agc shell — locked project: {locked_repo}", file=out)
        print(
            "Commands: setup [path] | do <description> | fix <notes> | chat | preview | diff | ok | drop | switch <id> | sync [id] | agent [agy|codex] | tasks | show [id] | clean | status | help | exit",
            file=out,
        )
        print("(System shell and directory changes with 'cd' are blocked.)", file=out, flush=True)

        while True:
            os.chdir(locked_repo)
            prompt = format_shell_prompt(controller, repo_name)
            try:
                if stdin is None:
                    line = input(prompt)
                else:
                    raw_line = stdin.readline()
                    if raw_line == "":
                        break
                    line = raw_line
            except KeyboardInterrupt:
                print("^C", file=out, flush=True)
                continue
            except EOFError:
                print("", file=out, flush=True)
                break

            tokens = tokenize_shell_line(line)
            if not tokens:
                continue

            if "--" in tokens:
                print(
                    "🔒 Passing raw '--' flags is blocked in agc shell.",
                    file=out,
                    flush=True,
                )
                continue

            cmd = tokens[0]
            if cmd not in SHELL_ALLOWED_COMMANDS:
                print(
                    f"🔒 Blocked in agc shell: '{cmd}' (no shell access or folders above the project).",
                    file=out,
                )
                print(
                    "Allowed: setup, do, fix, chat, preview, diff, ok, drop, switch, use, sync, rebase, agent, tasks, show, clean, status, pwd, clear, help, exit",
                    file=out,
                    flush=True,
                )
                continue

            if cmd in {"exit", "quit"}:
                if keep_alive:
                    print(
                        "🔒 --keep-open is active — 'exit' is disabled.",
                        file=out,
                        flush=True,
                    )
                    continue
                break

            if cmd == "pwd":
                print(f"🔒 Locked folder: {locked_repo} (leaving it is blocked)", file=out, flush=True)
                continue

            if cmd == "clear":
                print("\033[2J\033[H", end="", file=out, flush=True)
                continue

            if cmd == "help":
                topic = tokens[1] if len(tokens) > 1 else None
                if topic == "agent":
                    print("agent              Show the active task agent", file=out)
                    print("agent agy          Use Antigravity for the active task", file=out)
                    print("agent codex        Use Codex for the active task", file=out, flush=True)
                    continue
                if topic in allowed_help_topics:
                    out_ctx = redirect_stdout(out) if out is not sys.stdout else nullcontext()
                    err_ctx = redirect_stderr(out) if out is not sys.stdout else nullcontext()
                    with out_ctx, err_ctx:
                        try:
                            parser.parse_args([topic, "--help"])
                        except SystemExit:
                            pass
                else:
                    print_shell_help(locked_repo, out=out)
                continue

            if cmd == "agent":
                if len(tokens) > 2:
                    print("Usage: agent [agy|codex]", file=out, flush=True)
                    continue
                active = controller.current_active_task()
                if active is None:
                    print("No active task. Start one with: do <description> or chat.", file=out, flush=True)
                    continue
                if len(tokens) == 1:
                    print(f"Agent for {active['id']}: {active.get('agent', 'agy')}", file=out, flush=True)
                    continue
                try:
                    updated = controller.set_agent(active["id"], tokens[1])
                except (ValueError, RuntimeError) as exc:
                    print(f"Error: {exc}", file=out, flush=True)
                    continue
                print(f"✓ Agent for {updated['id']} set to: {updated['agent']}", file=out, flush=True)
                continue

            out_ctx = redirect_stdout(out) if out is not sys.stdout else nullcontext()
            err_ctx = redirect_stderr(out) if out is not sys.stdout else nullcontext()
            with out_ctx, err_ctx:
                try:
                    parsed = parser.parse_args(tokens)
                    execute_command(
                        parsed,
                        tail=[],
                        has_separator=False,
                        parser=parser,
                        controller=controller,
                        root=controller.root,
                    )
                except SystemExit:
                    pass
                except KeyboardInterrupt:
                    print("\nOperation interrupted (you remain in agc shell).", file=out, flush=True)
    finally:
        if saved_cwd.is_dir():
            os.chdir(saved_cwd)
    return 0
