"""Run locally queued Codex tasks on their assigned host."""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
from contextlib import ExitStack, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

from .codex_credentials import CodexCredentials
from .herdr import run_in_herdr
from .paths import controller_home, ensure_inside
from .project_folders import ProjectFolders
from .projects import ProjectRegistry
from .runners import MANAGED_AGENT_ADAPTER, MAX_OUTPUT_CHARS, WORKTREE_WRITE_DEFAULT
from .task_attachments import attachment_name


def enqueue_task(
    store, registry: ProjectRegistry, folders: ProjectFolders, host_id: str, project_id: str, task_id: str
) -> dict:
    project = registry.get_approved(project_id, folders)
    with project.locked_task(task_id) as task:
        recent_id = store.latest_task_runs(project_id, [task_id]).get(task_id)
        if recent_id is not None:
            run = store.get_run(recent_id)
            if run["host_id"] != host_id:
                raise RuntimeError("This task is already assigned to another host.")
            return run
        if task["agent"] != MANAGED_AGENT_ADAPTER:
            raise RuntimeError("The task must be assigned to Codex.")
        saved = task.get("savedWithoutRun")
        if ("submissionFingerprint" in task and not saved) or task["status"] not in {"queued", "planned"}:
            raise RuntimeError("This task cannot start a new sandbox.")
        files = None
        if saved:
            from .postgres_task_attachments import PostgresTaskAttachmentStore

            files = PostgresTaskAttachmentStore(store.dsn).read(project_id, task_id)
        return store.enqueue_run(
            f"run-{uuid4().hex}",
            agent_id=MANAGED_AGENT_ADAPTER,
            project_id=project_id,
            task_id=task_id,
            host_id=host_id,
            instruction=task["description"],
            request_scope=f"owner:start:{project_id}",
            idempotency_key=task_id,
            attachments=files,
        )

def can_retry_setup(task: dict, run: dict) -> bool:
    return (
        task["status"] in {"queued", "planned"} and not task.get("worktree")
        and task["agent"] == MANAGED_AGENT_ADAPTER and run["state"] in {"failed", "stopped"}
    )


def retry_task_setup(
    store, registry: ProjectRegistry, folders: ProjectFolders,
    host_id: str, project_id: str, task_id: str, failed_run_id: str,
) -> dict:
    project = registry.get_approved(project_id, folders)
    scope = f"owner:retry:{failed_run_id}"
    with project.locked_task(task_id) as task:
        recent_id = store.latest_task_runs(project_id, [task_id]).get(task_id)
        if recent_id is None:
            raise KeyError(failed_run_id)
        run = store.get_run(recent_id)
        if run["host_id"] != host_id:
            raise RuntimeError("The run belongs to another Mac.")
        if recent_id != failed_run_id:
            if run["request_scope"] == scope:
                return run
            raise RuntimeError("This run is no longer current. Refresh the task before retrying.")
        if not can_retry_setup(task, run):
            raise RuntimeError("This run cannot retry sandbox setup.")
        return store.enqueue_run(
            f"run-{uuid4().hex}", agent_id=MANAGED_AGENT_ADAPTER, project_id=project_id,
            task_id=task_id, host_id=host_id, instruction=run["instruction"],
            request_scope=scope, idempotency_key=failed_run_id, attachments=store.run_attachments(failed_run_id),
        )


def _run_command(command: list[str], *, cancelled=None) -> int | None:
    if cancelled is None:
        return subprocess.run(command, stdin=subprocess.DEVNULL, check=False).returncode
    if cancelled():
        return None
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        while True:
            if cancelled():
                return None
            try:
                return child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if child.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def conversation_instruction(run: dict, task: dict, dsn: str) -> str:
    from .postgres_conversations import PostgresConversationStore

    turns = PostgresConversationStore(dsn).context(run["project_id"], run["task_id"], run["run_id"])
    context = [
        {"user": turn["instruction"][:2000], "agent": turn["reply"][:3000]}
        for turn in reversed(turns)
    ]
    return (
        f"Attached task: {task['description']}\n\n"
        f"Recent conversation for reference (JSON): {json.dumps(context, ensure_ascii=False)}\n\n"
        f"Current user message:\n{run['instruction']}"
    )


def process_next_run(
    store, registry: ProjectRegistry, folders: ProjectFolders, host_id: str, worker_id: str, *,
    herdr: str | None = None,
    project_connections: dict[str, CodexCredentials] | None = None,
) -> bool:
    if project_connections is None:
        run = store.claim_next_run(host_id, worker_id)
    elif project_connections:
        run = store.claim_next_run(host_id, worker_id, project_ids=list(project_connections))
    else:
        return False
    if run is None:
        return False
    run_id = run["run_id"]
    task_id = run["task_id"]
    started = False
    reply = ""
    credentials = project_connections[run["project_id"]] if project_connections is not None else None

    def cancelled():
        return store.setup_stop_requested(run_id, worker_id)

    try:
        if run["agent_id"] != MANAGED_AGENT_ADAPTER:
            raise ValueError("This worker supports the registered Codex agent.")
        project = registry.get_approved(run["project_id"], folders)
        with ExitStack() as stack:
            if credentials is not None:
                try:
                    stack.enter_context(credentials.lease())
                except BlockingIOError:
                    if cancelled():
                        store.finish_setup_stop(run_id)
                    else:
                        store.defer_claimed_run(run_id, worker_id)
                    return False
                if not credentials.has_sign_in():
                    if cancelled():
                        store.finish_setup_stop(run_id)
                    else:
                        store.defer_claimed_run(run_id, worker_id)
                    return False
            scope = run.get("request_scope") or ""
            conversation = scope.startswith("owner:message:")
            task = stack.enter_context(project.managed_worktree(
                task_id, MANAGED_AGENT_ADAPTER, follow_up=conversation,
            ))
            uploads = None
            instruction = conversation_instruction(run, task, store.dsn) if conversation else run["instruction"]
            prompt = instruction if conversation else project.agent_prompt(instruction)
            if scope.startswith(("owner:submit:", "owner:retry:", "owner:start:", "owner:message:")):
                files = store.run_attachments(run_id)
                if files:
                    uploads = Path(stack.enter_context(TemporaryDirectory(prefix="agc-attachments-"))).resolve()
                    for name, content in files.items():
                        with (uploads / attachment_name(name)).open("xb") as file:
                            file.write(content)
                    prompt += "\n\nRead-only task attachments are available in /task-attachments."
            write_access = run["permissions_snapshot"].get("worktree_write", WORKTREE_WRITE_DEFAULT)
            reply_directory = Path(stack.enter_context(TemporaryDirectory(prefix="agc-reply-"))).resolve()
            reply_file = reply_directory / "reply.txt"
            reply_file.touch(mode=0o600, exist_ok=False)
            codex_home = stack.enter_context(credentials.run_home()) if credentials is not None else None
            sandbox = "workspace-write" if write_access else "read-only"
            interactive = (
                conversation and herdr is None and credentials is not None
                and os.environ.get("AGC_CODEX_QUESTIONS") == "1"
            )
            args = ["app-server", "--listen", "stdio://"] if interactive else [
                "exec", "--sandbox", sandbox, "--skip-git-repo-check",
                "--output-last-message", "/task-reply.txt", "--", prompt,
            ]
            execution = project.agent_command(
                task_id, run=run, attachment_directory=uploads,
                reply_file=None if interactive else reply_file, codex_home=codex_home, args=args,
            )
            if credentials is None:
                login = project.agent_command(task_id, run=run, args=["login", "--device-auth"])
                print(f"{run_id} requires Codex device sign-in for its isolated sandbox.", flush=True)
                login_exit = _run_command(login["command"], cancelled=cancelled)
                if login_exit is None:
                    store.finish_setup_stop(run_id)
                    return True
                if login_exit != 0 and not cancelled():
                    raise RuntimeError("Codex device sign-in failed.")
            if cancelled():
                store.finish_setup_stop(run_id)
                return True
            store.set_claimed_run_state(run_id, worker_id, "active")
            started = True
            if interactive:
                from .codex_questions import run_with_questions

                exit_code, reply = run_with_questions(
                    execution["command"], prompt, sandbox, store, run_id, worker_id,
                )
            elif herdr:
                def record_terminal(address: str, created_ms: int) -> None:
                    store.bind_herdr_terminal(run_id, worker_id, address, created_ms)
                    print(f"{run_id} is available in Herdr terminal {address}.", flush=True)

                exit_code = run_in_herdr(herdr, run_id, execution["worktree"], execution["command"], record_terminal)
            else:
                exit_code = _run_command(execution["command"])
            if exit_code == 0 and not interactive:
                try:
                    with reply_file.open("rb") as file:
                        reply = file.read(MAX_OUTPUT_CHARS).decode("utf-8", errors="replace").replace("\x00", "\ufffd").strip()
                except OSError as error:
                    print(f"{run_id}: Could not read the Codex reply: {error}", file=sys.stderr, flush=True)
    except (KeyError, OSError, RuntimeError, ValueError) as error:
        if not started and cancelled():
            store.finish_setup_stop(run_id)
            return True
        print(f"{run_id}: {error}", file=sys.stderr, flush=True)
        store.set_claimed_run_state(run_id, worker_id, "outcome_unknown" if started else "failed")
    else:
        if exit_code == 0:
            state = "finished"
        elif exit_code < 0 or exit_code in {130, 137, 143}:
            state = "outcome_unknown"
        else:
            state = "failed"
        if reply:
            store.set_claimed_run_state(run_id, worker_id, state, reply=reply)
        else:
            store.set_claimed_run_state(run_id, worker_id, state)
        print(f"{run_id}: {state} (exit code {exit_code})", flush=True)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    enqueue = commands.add_parser("enqueue", help="Queue the initial run for a local Codex task.")
    enqueue.add_argument("project_id")
    enqueue.add_argument("task_id")
    work = commands.add_parser("work", help="Process the local queue with Codex device sign-in.")
    work.add_argument("--once", action="store_true", help="Process at most one run, then exit.")
    work.add_argument("--herdr", help="Run the task in Herdr Core using this executable.")
    args = parser.parse_args(argv)

    dsn = os.environ.get("AGC_POSTGRES_DSN")
    host_id = os.environ.get("AGC_HOST_ID")
    working_folder = os.environ.get("ENV_WORKING_FOLDER")
    if not (dsn and host_id and working_folder):
        parser.error("Set AGC_POSTGRES_DSN, AGC_HOST_ID, and ENV_WORKING_FOLDER.")

    from psycopg import OperationalError

    from .postgres import IdempotencyConflict, PostgresStore

    try:
        root = controller_home()
        registry = ProjectRegistry(root)
        folders = ProjectFolders(working_folder)
        store = PostgresStore(dsn)
        store.migrate()
        if args.command == "enqueue":
            run = enqueue_task(store, registry, folders, host_id, args.project_id, args.task_id)
            print(json.dumps({key: run[key] for key in ("run_id", "task_id", "host_id", "state")}))
            return 0

        if args.herdr and (not Path(args.herdr).is_absolute() or not os.access(args.herdr, os.X_OK)):
            raise ValueError("Provide the absolute path to the Herdr Core executable.")
        root.mkdir(parents=True, exist_ok=True)
        with ensure_inside(root, "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("A worker already owns this controller directory.") from None
            with store.worker_host_lock(host_id):
                remote_sign_in = os.environ.get("AGC_REMOTE_CODEX_SIGN_IN") == "1"
                recovered = store.recover_interrupted_runs(host_id)
                if recovered:
                    print(f"{recovered} interrupted run(s) require manual inspection.", flush=True)
                worker_id = uuid4().hex
                while True:
                    connections = None
                    if remote_sign_in:
                        projects, _ = registry.list()
                        connections = {
                            entry["project_id"]: credentials
                            for entry in projects
                            if (credentials := CodexCredentials(root, entry["project_id"])).ready_for_run()
                        }
                    worked = process_next_run(
                        store, registry, folders, host_id, worker_id, herdr=args.herdr, project_connections=connections,
                    )
                    if args.once:
                        return 0
                    if not worked:
                        sleep(1)
    except KeyboardInterrupt:
        return 130
    except OperationalError:
        print("Worker could not connect to PostgreSQL.", file=sys.stderr)
    except (IdempotencyConflict, KeyError, OSError, RuntimeError, ValueError) as error:
        print(f"Worker error: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
