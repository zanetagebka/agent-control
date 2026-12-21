"""Execute parsed CLI commands and render results for the terminal."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .controller import ACTIVE_STATUSES, Controller
from .paths import project_root
from .projects import ProjectRegistry


def dump_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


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


def execute_command(
    args: argparse.Namespace,
    *,
    tail: list[str],
    has_separator: bool,
    parser: argparse.ArgumentParser,
    controller: Controller,
    root: Path,
    registry: ProjectRegistry | None = None,
) -> int:
    try:
        match args.command:
            case "help":
                if args.topic:
                    parser.parse_args([args.topic, "--help"])
                else:
                    parser.print_help()
                return 0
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
                path = args.path
                if path is not None and registry is not None:
                    controller = registry.attach(path)
                    path = None
                configured = controller.setup_project(
                    path,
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
                preview = controller.preview_diff(active["id"])
                reviewed = preview["task"]
                rev = preview["review"]
                print(f"[{reviewed['id']}] {reviewed['description']} ({reviewed['status']})")
                if rev["status"]:
                    print(rev["status"])
                print(rev["diff"] or "(No changes against main)")
            case "ok":
                print("⏳ Verifying the review and merging…", flush=True)
                merged = controller.quick_ok(args.task_id)
                short_sha = (merged.get("commit") or "")[:7]
                print(f"✓ [{merged['id']}] Merged the reviewed changes into main ({short_sha}): {merged['description']}")
                if merged.get("retainWorktree"):
                    print(f"The worktree changed during merge and was kept at {merged['worktree']}.")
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
                if registry is not None:
                    controller = registry.attach(args.path)
                    print(f"Attached {controller.load()['repository']}")
                else:
                    print(f"Attached {controller.attach_repository(args.path)}")
            case "projects" if registry is not None:
                projects, active_id = registry.list()
                for project in projects:
                    selected = "*" if project["project_id"] == active_id else " "
                    print(f"{selected} {project['project_id']} {project['repository']}")
            case "project" if registry is not None:
                selected = registry.select(args.project_id)
                print(f"Attached {selected.load()['repository']}")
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
        return report_command_error(exc)
    return 0


def report_command_error(exc: KeyError | RuntimeError | ValueError) -> int:
    message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
    print(f"Error: {message}", file=sys.stderr)
    return 1
