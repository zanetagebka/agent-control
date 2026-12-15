from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, TextIO

from .controller import ACTIVE_STATUSES, Controller
from .paths import project_root
from .runners import SUPPORTED_AGENTS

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


def dump_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def split_double_dash(argv: list[str]) -> tuple[list[str], list[str]]:
    if "--" not in argv:
        return argv, []
    idx = argv.index("--")
    return argv[:idx], argv[idx + 1 :]


def install_agc_shortcut() -> Path:
    local_bin = Path.home() / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    old_ac = local_bin / "ac"
    if old_ac.is_symlink():
        old_ac.unlink()

    for name in ("agc", "agc-shell"):
        target = project_root() / "bin" / name
        spot = local_bin / name
        if spot.exists() or spot.is_symlink():
            spot.unlink()
        spot.symlink_to(target)
    link = local_bin / "agc"

    zshrc = Path.home() / ".zshrc"
    export_line = 'export PATH="$HOME/.local/bin:$PATH"'
    existing = zshrc.read_text(encoding="utf-8") if zshrc.exists() else ""
    if ".local/bin" not in existing:
        prefix = "" if not existing or existing.endswith("\n") else "\n"
        with zshrc.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}{export_line}\n")
    return link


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


def print_compact_outcome(result: dict[str, Any]) -> None:
    task = result["task"]
    review = task.get("review") or {}
    stat = (review.get("stat") or "").strip()
    status = (review.get("status") or "").strip()
    print(f"[{task['id']}] Ready in worktree ({task.get('agent', 'agy')}): {task['description']}")
    if stat:
        print(stat)
    elif status:
        print(status)
    else:
        print("(No changes in tracked files)")
    if result.get("preview"):
        print(result["preview"]["output"])
    print('Next: agc fix <notes>  |  agc diff  |  agc ok  |  agc drop')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agc",
        description="Safe Git worktree and sandbox controller for Herdr + Antigravity/Codex workflows.",
        epilog=(
            "Phone shortcuts (no quotes needed): agc chat | agc do description... | "
            "agc preview | agc diff | agc fix notes... | agc ok | agc status"
        ),
    )
    sub = parser.add_subparsers(dest="command")

    # Phone-friendly shortcuts
    chat_p = sub.add_parser("chat", help="Start or reopen an interactive agent chat in an isolated worktree.")
    chat_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None)
    chat_p.add_argument("description", nargs="*", help="Task description (omit to reopen active task).")

    do_p = sub.add_parser("do", help="Create worktree, run prompt, show diff, and update phone preview.")
    do_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None)
    do_p.add_argument("--port", type=int, default=4173)
    do_p.add_argument("--no-preview", action="store_true")
    do_p.add_argument("description", nargs="+", help="Instruction for the coding agent.")

    fix_p = sub.add_parser("fix", help="Send follow-up changes to the active task worktree and refresh preview.")
    fix_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None)
    fix_p.add_argument("--port", type=int, default=4173)
    fix_p.add_argument("--no-preview", action="store_true")
    fix_p.add_argument("note", nargs="+", help="Follow-up instructions.")

    prev_p = sub.add_parser("preview", help="Start or switch localhost Docker preview for the active task.")
    prev_p.add_argument("task_id", nargs="?", default=None)
    prev_p.add_argument("--port", type=int, default=4173)

    diff_p = sub.add_parser("diff", help="Show human-readable diff for the active task.")
    diff_p.add_argument("task_id", nargs="?", default=None)

    ok_p = sub.add_parser("ok", help="Run offline Docker check and fast-forward merge active task into main.")
    ok_p.add_argument("task_id", nargs="?", default=None)

    drop_p = sub.add_parser("drop", help="Reject the active task without touching main.")
    drop_p.add_argument("task_id", nargs="?", default=None)

    sub.add_parser("tasks", help="Show a readable list of all tasks with short descriptions.")
    show_p = sub.add_parser("show", help="Show details, follow-ups, touched files, and history for a task.")
    show_p.add_argument("task_id", nargs="?", default=None, help="Task ID or number (e.g. 8 or task-0008).")
    for sw_name in ("switch", "use"):
        sw_p = sub.add_parser(sw_name, help="Switch the active task worktree (e.g. switch 6 or use 6).")
        sw_p.add_argument("task_id", nargs="?", default=None, help="Task ID or number (omit to list open worktrees).")
        sw_p.add_argument("--preview", action="store_true", help="Also switch localhost preview to this worktree.")
        sw_p.add_argument("--port", type=int, default=4173)
    for sy_name in ("sync", "rebase"):
        sy_p = sub.add_parser(sy_name, help="Rebase a task worktree onto the latest main (--resolve to use agent).")
        sy_p.add_argument("task_id", nargs="?", default=None, help="Task ID or number (defaults to active task).")
        sy_p.add_argument("--resolve", action="store_true", help="If git rebase conflicts, re-apply changes via agent.")
        sy_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None)
        sy_p.add_argument("--port", type=int, default=4173)
        sy_p.add_argument("--no-preview", action="store_true")
    sub.add_parser("clean", help="Remove leftover worktrees, branches, and Docker containers for finished tasks.")
    setup_p = sub.add_parser("setup", help="Guided project setup: detect tests and a static preview directory.")
    setup_p.add_argument("path", nargs="?", default=None, help="Project Git repository (defaults to attached repository).")
    setup_p.add_argument("--test", default=None, help="Override detected test command, e.g. 'npm test'.")
    setup_p.add_argument("--preview-dir", default=None, help="Override detected static preview directory, e.g. dist or build.")

    sub.add_parser("status", help="Show compact summary of repository and tasks.")
    shell_p = sub.add_parser(
        "shell",
        help="Open a locked controller REPL pinned to the attached repository (no cd or raw shell).",
    )
    shell_p.add_argument("--repo", default=None, help="Attach or verify this repository path on startup.")
    shell_p.add_argument(
        "--keep-open",
        action="store_true",
        help="Disable 'exit'/'quit' so a dedicated Herdr pane stays permanently open.",
    )
    sub.add_parser("install", help="Install ~/.local/bin/agc and ~/.local/bin/agc-shell shortcuts.")
    help_p = sub.add_parser("help", help="Show help (phone-friendly alias for --help).")
    help_p.add_argument("topic", nargs="?", default=None, help="Optional subcommand name.")

    # Explicit low-level commands (JSON output)
    sub.add_parser("init", help="Initialize the controller state directory.")

    repo_p = sub.add_parser("repo", help="Attach a clean Git repository.")
    repo_p.add_argument("path", help="Absolute or relative path to a clean Git repository.")

    new_p = sub.add_parser("new", help="Add a new task to the queue.")
    new_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default="agy", help="Agent for this task.")
    new_p.add_argument("description", nargs="+", help="Task description.")

    agent_p = sub.add_parser("agent", help="Switch the coding agent assigned to a task.")
    agent_p.add_argument("task_id")
    agent_p.add_argument("agent", choices=SUPPORTED_AGENTS)

    for simple_cmd, help_text in (
        ("plan", "Record the safety plan for a queued task."),
        ("run", "Create an isolated Git worktree for a planned task."),
        ("review", "Record a diff and status snapshot against the task base commit."),
        ("resume", "Reopen a changes_requested task in the same worktree."),
        ("accept", "Commit and fast-forward merge an approved task into clean main."),
        ("approve", "Mark an awaiting_approval task accepted without merging."),
        ("reject", "Reject a task while retaining its worktree for inspection."),
    ):
        p = sub.add_parser(simple_cmd, help=help_text)
        p.add_argument("task_id")

    for launch_cmd, help_text in (
        ("launch", "Launch the configured coding agent inside the task worktree."),
        ("agent-cmd", "Print the exact runner invocation for the task's coding agent."),
    ):
        p = sub.add_parser(launch_cmd, help=help_text)
        p.add_argument("task_id")
        p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None)

    sandbox_p = sub.add_parser("sandbox", help="Run an offline Docker check command in the task worktree.")
    sandbox_p.add_argument("task_id")

    changes_p = sub.add_parser("changes", help="Request follow-up changes in the same worktree.")
    changes_p.add_argument("task_id")
    changes_p.add_argument("note", nargs="+", help="Description of the requested changes.")

    sub.add_parser("list", help="List all tasks as JSON.")
    return parser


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
                    _execute_command(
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


def _execute_command(
    args: argparse.Namespace,
    *,
    tail: list[str],
    has_separator: bool,
    parser: argparse.ArgumentParser,
    controller: Controller,
    root: Path,
) -> int:
    try:
        match args.command:
            case "help":
                if args.topic:
                    parser.parse_args([args.topic, "--help"])
                else:
                    parser.print_help()
                return 0
            case "shell":
                return run_locked_shell(controller, repo=args.repo, keep_open=args.keep_open)
            case "install":
                link = install_agc_shortcut()
                shell_link = link.parent / "agc-shell"
                print("Installed shortcuts:")
                print(f"  {link} -> {project_root() / 'bin' / 'agc'}")
                print(f"  {shell_link} -> {project_root() / 'bin' / 'agc-shell'}")
                print("Run 'source ~/.zshrc' once in already-open shells, then use: agc help  or  exec agc shell")
            case "status":
                state = controller.load()
                print(f"Repository: {state.get('repository') or '(none)'}")
                tasks = state.get("tasks", [])
                active = controller.current_active_task()
                if active:
                    print(
                        f"Active:     {active['id']} [{active['status']}] ({active.get('agent', 'agy')}) — {active['description']}"
                    )
                else:
                    print("Active:     (none)")
                for item in tasks[-5:]:
                    print(f"  - {item['id']} [{item['status']}] {item['description']}")
            case "setup":
                configured = controller.setup_project(
                    args.path,
                    test_command=args.test,
                    preview_directory=args.preview_dir,
                )
                profile = configured["config"]
                print(f"✓ Project configured: {configured['repository']}")
                print(f"Type:    {profile['projectType']}")
                test_cmd = profile.get("testCommand")
                preview_dir = profile.get("previewDirectory")
                print(f"Test:    {' '.join(test_cmd) if test_cmd else '(not configured)'}")
                print(f"Preview: {preview_dir or '(not configured)'}")
                for note in profile.get("notes") or []:
                    print(f"Note: {note}")
                print("Next: do <description> | chat | status")
            case "switch" | "use":
                if not args.task_id:
                    open_items = [i for i in controller.summarize_tasks() if i["status"] in ACTIVE_STATUSES]
                    if not open_items:
                        print("No open worktrees to switch to.")
                    else:
                        print("Open tasks (use: switch <id> or use <id>):")
                        for item in open_items:
                            marker = "*" if item["isActive"] else " "
                            print(f"{marker} {item['id']} [{item['status']}] ({item['agent']}) — {item['description']}")
                    return 0
                switched = controller.switch_task(args.task_id)
                print(f"✓ Active worktree: {switched['id']} [{switched['status']}] ({switched.get('agent', 'agy')}) — {switched['description']}")
                if args.preview:
                    info = controller.preview(switched["id"], port=args.port)
                    print(f"✓ [{info['task']['id']}] {info['output']}")
            case "sync" | "rebase":
                res = controller.sync_task(
                    args.task_id,
                    resolve_with_agent=args.resolve,
                    agent=args.agent,
                    port=args.port,
                    start_preview=not args.no_preview,
                )
                t = res["task"]
                if res["alreadyUpToDate"]:
                    print(f"✓ [{t['id']}] Worktree is already up to date with main.")
                elif res["usedAgent"]:
                    print_compact_outcome({"task": t, "preview": res["preview"]})
                else:
                    print(f"✓ [{t['id']}] Rebased onto the latest main. Next: preview | diff | ok")
                    if res["preview"]:
                        print(res["preview"]["output"])
            case "tasks":
                items = controller.summarize_tasks()
                if not items:
                    print("No tasks.")
                else:
                    print(f"Tasks ({len(items)}):")
                    for item in items:
                        marker = "*" if item["isActive"] else " "
                        desc = item["description"]
                        files = item["files"]
                        hint = ""
                        if files and (desc == "Interactive chat session" or item["isActive"]):
                            shown = ", ".join(files[:3])
                            extra = f" +{len(files) - 3}" if len(files) > 3 else ""
                            hint = f" [{shown}{extra}]"
                        elif item.get("changeRequest"):
                            hint = f" (follow-up: {item['changeRequest']})"
                        print(f"{marker} {item['id']} [{item['status']}] ({item['agent']}) — {desc}{hint}")
            case "show":
                details = controller.inspect_task(args.task_id)
                task = details["task"]
                print(f"Task:      {task['id']} [{task['status']}] (agent: {task.get('agent', 'agy')})")
                print(f"Description: {task['description']}")
                if details["followUps"]:
                    print("Follow-ups:")
                    for note in details["followUps"]:
                        print(f"  - {note}")
                if task.get("branch"):
                    commit_info = f" (commit: {task['commit'][:7]})" if task.get("commit") else ""
                    print(f"Branch:     {task['branch']}{commit_info}")
                print("Files:")
                if details["statusShort"]:
                    for line in details["statusShort"].splitlines():
                        print(f"  {line}")
                if details["stat"]:
                    for line in details["stat"].splitlines():
                        print(f"  {line}")
                if not details["statusShort"] and not details["stat"]:
                    print("  (No changes against main)")
                events = task.get("events") or []
                if events:
                    print("History:")
                    for ev in events[-6:]:
                        stamp = str(ev.get("at", ""))[:16].replace("T", " ")
                        first_line = str(ev.get("message", "")).splitlines()[0]
                        print(f"  {stamp}  {first_line}")
            case "chat":
                prompt_text = " ".join(args.description).strip()
                if prompt_text:
                    task = controller.start_task(prompt_text, agent=args.agent)
                    chosen = task["agent"]
                    init_args = (
                        ["-i", Controller.agent_prompt(prompt_text)]
                        if chosen == "agy"
                        else Controller._headless_prompt_args(chosen, prompt_text, resume_conversation=False)
                    )
                else:
                    try:
                        task = controller.ensure_worktree_ready()
                    except RuntimeError:
                        task = controller.start_task("Interactive chat session", agent=args.agent)
                    chosen = args.agent or task.get("agent") or "agy"
                    init_args = []
                print(f"[{task['id']}] Worktree: {task['worktree']} (agent: {chosen})")
                controller.launch(task["id"], agent=chosen, args=[*init_args, *tail])
                print(f"[{task['id']}] Session finished. Next: agc preview | agc diff | agc ok")
            case "do":
                instruction = " ".join(args.description)
                if len(args.description) == 1:
                    try:
                        existing = controller.get(instruction)
                    except KeyError:
                        existing = None
                    if existing is not None:
                        number = existing["id"].removeprefix("task-")
                        raise ValueError(
                            f"{existing['id']} already exists. Use: switch {number}, then fix <change description>."
                        )
                print(f"▶ Preparing task: {instruction}", flush=True)
                outcome = controller.quick_do(
                    instruction,
                    agent=args.agent,
                    port=args.port,
                    start_preview=not args.no_preview,
                )
                print_compact_outcome(outcome)
            case "fix":
                note = " ".join(args.note)
                print(f"▶ Resuming active task with follow-up: {note}", flush=True)
                outcome = controller.quick_fix(
                    note,
                    agent=args.agent,
                    port=args.port,
                    start_preview=not args.no_preview,
                )
                print_compact_outcome(outcome)
            case "preview":
                info = controller.preview(args.task_id, port=args.port)
                print(f"✓ [{info['task']['id']}] {info['output']}")
            case "diff":
                active = controller.active_task(args.task_id)
                reviewed = controller.review(active["id"])
                rev = reviewed["review"]
                print(f"[{reviewed['id']}] {reviewed['description']} ({reviewed['status']})")
                if rev["status"]:
                    print(rev["status"])
                print(rev["diff"] or "(No changes against main)")
            case "ok":
                print("⏳ Running the offline Docker check and merging…", flush=True)
                merged = controller.quick_ok(args.task_id)
                short_sha = (merged.get("commit") or "")[:7]
                print(
                    f"✓ [{merged['id']}] Offline check passed; merged into main ({short_sha}), cleaned worktree and Docker: {merged['description']}"
                )
            case "drop":
                active = controller.active_task(args.task_id)
                dropped = controller.reject(active["id"])
                print(
                    f"✓ [{dropped['id']}] Task discarded; worktree and Docker cleaned (main untouched)."
                )
            case "clean":
                res = controller.cleanup_finished()
                wt_count = len(res["cleanedWorktrees"])
                ct_count = len(res["removedContainers"])
                print(f"✓ Cleaned finished worktrees: {wt_count}, removed Docker containers: {ct_count}.")
            case "init":
                controller.init()
                print(f"Initialized {root}")
            case "repo":
                print(f"Attached {controller.attach_repository(args.path)}")
            case "new":
                dump_json(controller.create(" ".join(args.description), agent=args.agent))
            case "agent":
                dump_json(controller.set_agent(args.task_id, args.agent))
            case "plan":
                dump_json(controller.plan(args.task_id))
            case "run":
                dump_json(controller.run(args.task_id))
            case "launch":
                dump_json(controller.launch(args.task_id, agent=args.agent, args=tail))
            case "agent-cmd":
                dump_json(controller.agent_command(args.task_id, agent=args.agent, args=tail))
            case "sandbox":
                if not has_separator or not tail:
                    raise ValueError("Use: sandbox task-0001 -- command [args...]")
                dump_json(controller.sandbox(args.task_id, tail))
            case "approve":
                dump_json(controller.approve(args.task_id))
            case "review":
                dump_json(controller.review(args.task_id))
            case "changes":
                dump_json(controller.request_changes(args.task_id, " ".join(args.note)))
            case "resume":
                dump_json(controller.resume(args.task_id))
            case "accept":
                dump_json(controller.accept_and_merge(args.task_id))
            case "reject":
                dump_json(controller.reject(args.task_id))
            case "list":
                dump_json(controller.list())
            case _:
                parser.print_help()
                return 1
    except (KeyError, RuntimeError, ValueError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(f"Error: {message}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not raw:
        parser.print_help()
        return 0

    head, tail = split_double_dash(raw)
    has_separator = "--" in raw
    args = parser.parse_args(head)

    default_home = project_root() / ".agent-control"
    root = Path(os.environ.get("AGENT_CONTROL_HOME") or default_home).resolve()
    controller = Controller(root)
    return _execute_command(
        args,
        tail=tail,
        has_separator=has_separator,
        parser=parser,
        controller=controller,
        root=root,
    )


def shell_main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    filtered = [arg for arg in raw if arg not in {"-l", "--login"}]
    return main(["shell", *filtered])
