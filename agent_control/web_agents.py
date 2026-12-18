"""Owner-facing agent settings endpoints."""

import re

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool, StrictInt

from .runners import MANAGED_AGENT_ADAPTER, WORKTREE_WRITE_DEFAULT


class PermissionUpdate(BaseModel):
    expected_version: StrictInt = Field(ge=1, le=2**63 - 1)
    changes: dict[str, StrictBool] = Field(min_length=1)


def _settings(agent: dict) -> dict:
    can_write = agent["adapter"] == MANAGED_AGENT_ADAPTER
    return {
        "agent_id": agent["agent_id"],
        "adapter": agent["adapter"],
        "permissions_version": agent["permissions_version"],
        "permissions": {
            "worktree_write": {
                "enabled": can_write and agent["permissions"].get("worktree_write", WORKTREE_WRITE_DEFAULT) is True,
                "available": can_write,
                "default": WORKTREE_WRITE_DEFAULT,
            },
            "unrestricted_network": {"enabled": False, "available": False, "default": False},
        },
        "applies_to": "new_runs",
    }


def agent_routes(postgres_dsn, require_origin, failure) -> APIRouter:
    router = APIRouter()
    store = None
    if postgres_dsn:
        from .postgres_agents import PermissionsVersionMismatch, PostgresAgentStore
        from .postgres_runs import IdempotencyConflict

        store = PostgresAgentStore(postgres_dsn)

    def database():
        if store is None:
            raise failure(503, "database_unavailable", "PostgreSQL is unavailable")
        return store

    def get_agent(agent_id: str) -> dict:
        agent = database().get_agent(agent_id)
        if agent is None:
            raise failure(404, "agent_not_found", "Agent not found")
        return agent

    @router.get("/agents")
    def agents():
        return {"agents": [_settings(agent) for agent in database().list_agents()]}

    @router.get("/agents/{agent_id}/permissions")
    def permissions(agent_id: str):
        return _settings(get_agent(agent_id))

    @router.patch("/agents/{agent_id}/permissions", dependencies=[Depends(require_origin)])
    def update_permissions(agent_id: str, selection: PermissionUpdate, request: Request):
        keys = request.headers.getlist("Idempotency-Key")
        if len(keys) != 1 or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", keys[0]):
            raise failure(400, "invalid_idempotency_key", "A valid Idempotency-Key is required")
        available = _settings(get_agent(agent_id))["permissions"]
        if any(key not in available or not available[key]["available"] for key in selection.changes):
            raise failure(422, "permission_unsupported", "The agent sandbox does not support this permission")
        try:
            version = database().update_permissions(
                agent_id, selection.expected_version, selection.changes, idempotency_key=keys[0],
            )
        except KeyError:
            raise failure(404, "agent_not_found", "Agent not found") from None
        except PermissionsVersionMismatch:
            raise failure(409, "permissions_version_mismatch", "Permissions have changed. Reload and try again.") from None
        except IdempotencyConflict:
            raise failure(409, "idempotency_conflict", "This request key has already been used") from None
        return {"permissions_version": version, "applies_to": "new_runs"}

    return router
