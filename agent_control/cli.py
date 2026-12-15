"""Entry points for agc and agc-shell."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .cli_commands import execute_command, report_command_error
from .cli_parser import build_parser
from .cli_shell import run_locked_shell as run_locked_shell
from .cli_shell import tokenize_shell_line as tokenize_shell_line
from .controller import Controller
from .paths import project_root
from .projects import ProjectRegistry


def split_double_dash(argv: list[str]) -> tuple[list[str], list[str]]:
    if "--" not in argv:
        return argv, []
    idx = argv.index("--")
    return argv[:idx], argv[idx + 1 :]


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
    registry = ProjectRegistry(root)
    try:
        controller = Controller(root) if args.command in {"help", "install"} else registry.current()
        if args.command == "shell":
            requested = args.repo or os.environ.get("AGC_SHELL_REPO")
            if requested:
                controller = registry.attach(requested, select=False)
                requested = controller.load()["repository"]
            return run_locked_shell(controller, repo=requested, keep_open=args.keep_open)
    except (KeyError, RuntimeError, ValueError) as exc:
        return report_command_error(exc)
    return execute_command(
        args,
        tail=tail,
        has_separator=has_separator,
        parser=parser,
        controller=controller,
        root=root,
        registry=registry,
    )


def shell_main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    filtered = [arg for arg in raw if arg not in {"-l", "--login"}]
    return main(["shell", *filtered])
