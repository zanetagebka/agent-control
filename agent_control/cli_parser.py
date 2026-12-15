"""Argument definitions shared by the terminal CLI and the Herdr shell."""

import argparse

from .runners import SUPPORTED_AGENTS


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

    repo_p = sub.add_parser("repo", help="Register or select a local Git repository.")
    repo_p.add_argument("path", help="Absolute or relative path to a clean Git repository.")
    sub.add_parser("projects", help="List registered repositories and their project IDs.")
    project_p = sub.add_parser("project", help="Select a registered repository by project ID.")
    project_p.add_argument("project_id")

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
