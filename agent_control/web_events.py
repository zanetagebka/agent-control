"""Replay a task's committed events as server-sent events."""

import asyncio
import json
import re
from collections.abc import Callable
from time import monotonic

from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse


POLL_SECONDS = 2
STREAM_SECONDS = 60
MAX_EVENT_ID = 2**63 - 1


def resume_cursor(after: int, last_event_ids: list[str]) -> int:
    if not last_event_ids:
        return after
    if len(last_event_ids) != 1 or not re.fullmatch(r"[0-9]{1,19}", last_event_ids[0]):
        raise ValueError("Invalid event cursor")
    cursor = int(last_event_ids[0])
    if cursor > MAX_EVENT_ID:
        raise ValueError("Invalid event cursor")
    return max(after, cursor)


def task_event_stream(read_page: Callable[[int], list[dict] | None], after: int) -> StreamingResponse:
    async def frames():
        cursor = after
        deadline = monotonic() + STREAM_SECONDS
        while monotonic() < deadline:
            page = await asyncio.to_thread(read_page, cursor)
            if page is None:
                return
            if not page:
                yield ": keepalive\n\n"
                await asyncio.sleep(POLL_SECONDS)
                continue
            for event in page:
                cursor = event["event_id"]
                data = json.dumps(jsonable_encoder(event), separators=(",", ":"))
                yield f"id: {cursor}\ndata: {data}\n\n"

    return StreamingResponse(
        frames(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
