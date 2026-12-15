"""Detect project defaults without mutating controller state."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def detect_project_config(repository: str | Path) -> dict[str, Any]:
    repo = Path(repository).resolve()
    config: dict[str, Any] = {
        "projectType": "unknown",
        "testCommand": None,
        "previewDirectory": None,
        "notes": [],
    }
    package_json = repo / "package.json"
    if package_json.is_file():
        config["projectType"] = "node"
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts", {})
        except (OSError, json.JSONDecodeError):
            scripts = {}
        if isinstance(scripts, dict) and "test" in scripts:
            config["testCommand"] = ["npm", "test"]
        else:
            config["notes"].append("No npm test script was detected; choose a test command manually.")
    elif (repo / "pyproject.toml").is_file() or (repo / "tests").is_dir():
        config.update({"projectType": "python", "testCommand": ["python3", "-m", "unittest"]})
    elif (repo / "Cargo.toml").is_file():
        config.update({"projectType": "rust", "testCommand": ["cargo", "test"]})
    elif (repo / "go.mod").is_file():
        config.update({"projectType": "go", "testCommand": ["go", "test", "./..."]})

    for candidate in ("dist", "build", "out", "public"):
        if (repo / candidate / "index.html").is_file():
            config["previewDirectory"] = candidate
            break
    if config["previewDirectory"] is None:
        config["notes"].append("No static preview directory was detected; preview is disabled until configured.")
    return config


def default_check_command(worktree: str | Path) -> list[str]:
    wt = Path(worktree)
    if (wt / "package.json").is_file():
        return ["npm", "test"]
    if (wt / "tests").is_dir() or (wt / "pyproject.toml").is_file():
        return ["python3", "-m", "unittest"]
    if (wt / "dist" / "index.html").is_file():
        return [
            "sh",
            "-ceu",
            "test -f dist/index.html && (! test -f dist/app.js || node --check dist/app.js)",
        ]
    return ["python3", "--version"]
