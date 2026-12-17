"""Paths shared by the controller, state store, and runners."""

import os
from pathlib import Path


def ensure_inside(base: Path, *segments: str) -> Path:
    resolved_base = base.resolve()
    target = resolved_base.joinpath(*segments).resolve()
    if target != resolved_base and not target.is_relative_to(resolved_base):
        raise ValueError("Refusing a path outside the controller directory.")
    return target


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def controller_home() -> Path:
    return Path(os.environ.get("AGENT_CONTROL_HOME") or project_root() / ".agent-control").resolve()
