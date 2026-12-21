"""Run an isolated Codex turn with a phone question tool."""

import asyncio
import json
import os
import signal
from dataclasses import dataclass
from contextlib import suppress
from time import monotonic
from uuid import uuid4

from .postgres_decisions import PostgresDecisionStore
from .runners import MAX_OUTPUT_CHARS

_TOOL = {
    "name": "agc_choose",
    "description": (
        "Pause this turn to ask the owner to choose between two or three options. "
        "Use for task clarification only. Never ask for secrets or permissions."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["question", "options"],
        "additionalProperties": False,
    },
}


_WRITE_TOOL = {
    "name": "agc_request_worktree_write",
    "description": (
        "Ask the owner to enable worktree write access when the current read-only turn cannot finish the task. "
        "Explain the specific change you need to make. This tool cannot grant permissions."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
        "additionalProperties": False,
    },
}
_WRITE_OPTIONS = {
    "decline": "Continue without write access",
    "end_turn": "End this turn",
}


@dataclass
class PendingQuestion:
    decision_id: str
    request_id: int | str
    options: dict[str, str]
    deadline: float
    kind: str


def _question(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("Invalid question arguments.")
    question, options = arguments.get("question"), arguments.get("options")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500 or "\x00" in question:
        raise ValueError("Enter a question of up to 500 characters.")
    if not isinstance(options, list) or not 2 <= len(options) <= 3 or any(
        not isinstance(label, str) or not 1 <= len(label.strip()) <= 120 or "\x00" in label
        for label in options
    ):
        raise ValueError("Provide two or three options of up to 120 characters each.")
    if len({label.strip() for label in options}) != len(options):
        raise ValueError("Provide distinct options.")
    return question.strip(), {str(index): label.strip() for index, label in enumerate(options, 1)}


def _write_request(arguments):
    reason = arguments.get("reason") if isinstance(arguments, dict) else None
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or "\x00" in reason:
        raise ValueError("Explain why write access is needed in up to 500 characters.")
    return reason.strip(), _WRITE_OPTIONS


async def _run(command, prompt, sandbox, store, run_id, worker_id):
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True, limit=8 * 1024 * 1024,
    )
    decisions = PostgresDecisionStore(store.dsn)
    pending = None
    reply = ""
    tools = {_TOOL["name"]: (_TOOL, _question, "question")}
    if sandbox == "read-only":
        tools[_WRITE_TOOL["name"]] = (_WRITE_TOOL, _write_request, "worktree_write")

    async def send(payload):
        process.stdin.write((json.dumps(payload) + "\n").encode())
        await process.stdin.drain()

    async def read():
        line = await process.stdout.readline()
        if not line:
            raise RuntimeError("Codex disconnected before confirming the result.")
        return json.loads(line)

    async def request(request_id, method, params):
        await send({"id": request_id, "method": method, "params": params})
        async with asyncio.timeout(90):
            while True:
                message = await read()
                if "method" in message and "id" in message:
                    await reject(message)
                elif message.get("id") == request_id:
                    if "result" not in message:
                        raise RuntimeError(f"Codex rejected {method}.")
                    return message["result"]

    async def reject(message):
        await send({
            "id": message["id"], "error": {"code": -32601, "message": "Unsupported server request."},
        })

    tool_instructions = (
        "Use agc_choose when the owner needs to choose between task options. "
        "Wait for the tool result and then continue the current request."
    )
    if sandbox == "read-only":
        tool_instructions += (
            " This turn is read-only. If completing the user's request requires editing project files, "
            "or the user explicitly asks you to request write access, call agc_request_worktree_write "
            "with a short reason. Wait for the owner's decision. A tool response cannot grant write access."
        )

    try:
        await request(1, "initialize", {
            "clientInfo": {"name": "agent-control", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        })
        await send({"method": "initialized"})
        thread = await request(2, "thread/start", {
            "cwd": "/workspace", "approvalPolicy": "never", "sandbox": sandbox,
            "dynamicTools": [tool for tool, _, _ in tools.values()],
            "developerInstructions": tool_instructions,
        })
        print(f"{run_id}: Codex App Server started ({sandbox}); registered tools: {', '.join(tools)}.", flush=True)
        thread_id = thread["thread"]["id"]
        # Notifications may precede the reply to turn/start, so process them in the main loop.
        await send({"id": 3, "method": "turn/start", "params": {
            "threadId": thread_id, "input": [{"type": "text", "text": prompt, "textElements": []}],
        }})
        turn_id = None
        deadline = monotonic() + 3600
        async with asyncio.TaskGroup() as group:
            incoming = group.create_task(read())
            while True:
                remaining = (pending.deadline if pending else deadline) - monotonic()
                if remaining <= 0:
                    incoming.cancel()
                    raise RuntimeError("Codex turn or decision timed out.")
                ready, _ = await asyncio.wait({incoming}, timeout=min(remaining, 1))
                if not ready:
                    if pending:
                        choice = decisions.selected_option(pending.decision_id, run_id=run_id)
                        if choice is not None:
                            if pending.kind == "worktree_write" and choice == "end_turn":
                                incoming.cancel()
                                store.set_claimed_run_state(run_id, worker_id, "active")
                                return 0, (
                                    "This turn ended without granting write access. "
                                    "Send a new message to continue with the permissions saved in Agents."
                                )
                            answer = pending.options[choice]
                            if pending.kind == "worktree_write":
                                answer = "Write access was declined. Continue only with read-only work."
                            await send({
                                "id": pending.request_id,
                                "result": {"success": True, "contentItems": [{
                                    "type": "inputText", "text": answer,
                                }]},
                            })
                            store.set_claimed_run_state(run_id, worker_id, "active")
                            pending = None
                    continue
                message = incoming.result()
                method, params = message.get("method"), message.get("params", {})
                if method is None and message.get("id") == 3:
                    if "result" not in message:
                        raise RuntimeError("Codex rejected turn/start.")
                    turn_id = message["result"]["turn"]["id"]
                elif method == "turn/started" and params.get("threadId") == thread_id:
                    turn_id = params["turn"]["id"]
                elif "id" in message and method:
                    if (
                        method == "item/tool/call" and isinstance(params.get("tool"), str)
                        and params["tool"] in tools
                        and params.get("threadId") == thread_id and turn_id
                        and params.get("turnId") == turn_id and pending is None
                    ):
                        _, parse, kind = tools[params["tool"]]
                        try:
                            question, options = parse(params.get("arguments"))
                        except ValueError as error:
                            await send({
                                "id": message["id"], "error": {"code": -32602, "message": str(error)},
                            })
                        else:
                            decision_id = f"decision-{uuid4().hex}"
                            decisions.open_question(
                                decision_id, run_id=run_id, question=question, options=options, kind=kind,
                            )
                            pending = PendingQuestion(
                                decision_id, message["id"], options, min(deadline, monotonic() + 900), kind,
                            )
                    else:
                        await reject(message)
                elif params.get("threadId") == thread_id:
                    if method == "item/completed" and params.get("turnId") == turn_id:
                        item = params["item"]
                        if item["type"] == "agentMessage":
                            reply = item["text"][:MAX_OUTPUT_CHARS].replace("\x00", "\ufffd").strip()
                    elif method == "turn/completed" and params["turn"]["id"] == turn_id:
                        if pending:
                            raise RuntimeError("Codex ended the turn while a decision was pending.")
                        status = params["turn"]["status"]
                        return {"completed": 0, "failed": 1}.get(status, 130), reply
                incoming = group.create_task(read())
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.communicate(), timeout=5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()


def run_with_questions(command, prompt, sandbox, store, run_id, worker_id):
    try:
        return asyncio.run(_run(command, prompt, sandbox, store, run_id, worker_id))
    except (ExceptionGroup, KeyError, TypeError, TimeoutError) as error:
        raise RuntimeError("Could not complete the Codex App Server turn.") from error
