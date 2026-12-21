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


@dataclass
class PendingQuestion:
    decision_id: str
    request_id: int | str
    options: dict[str, str]
    deadline: float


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


async def _run(command, prompt, sandbox, store, run_id, worker_id):
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True, limit=8 * 1024 * 1024,
    )
    decisions = PostgresDecisionStore(store.dsn)
    pending = None
    reply = ""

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

    try:
        await request(1, "initialize", {
            "clientInfo": {"name": "agent-control", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        })
        await send({"method": "initialized"})
        thread = await request(2, "thread/start", {
            "cwd": "/workspace", "approvalPolicy": "never", "sandbox": sandbox,
            "dynamicTools": [_TOOL],
        })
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
                            await send({
                                "id": pending.request_id,
                                "result": {"success": True, "contentItems": [{
                                    "type": "inputText", "text": pending.options[choice],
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
                        method == "item/tool/call" and params.get("tool") == _TOOL["name"]
                        and params.get("threadId") == thread_id and turn_id
                        and params.get("turnId") == turn_id and pending is None
                    ):
                        try:
                            question, options = _question(params.get("arguments"))
                        except ValueError as error:
                            await send({
                                "id": message["id"], "error": {"code": -32602, "message": str(error)},
                            })
                        else:
                            decision_id = f"decision-{uuid4().hex}"
                            decisions.open_question(decision_id, run_id=run_id, question=question, options=options)
                            pending = PendingQuestion(
                                decision_id, message["id"], options, min(deadline, monotonic() + 900),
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
