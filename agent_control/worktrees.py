"""Git operations for a project's task worktrees.

The caller selects the task, checks its state, and holds the controller lock
around mutations that also update task state.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unicodedata
from itertools import count
from pathlib import Path
from typing import Any

from .paths import ensure_inside
from .review import capture_worktree_review

PROJECT_SANDBOX_DIR = ".agent-sandbox"
WORKTREES_DIR = "worktrees"


def _git(cwd: str | Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def run_git(cwd: str | Path, args: list[str]) -> str:
    completed = _git(cwd, args)
    if completed.returncode != 0:
        raise RuntimeError(f"Git command failed: git {' '.join(args)}\n{completed.stderr.strip()}")
    return completed.stdout.strip()


def _sandbox_root(repository: Path) -> Path:
    sandbox = repository / PROJECT_SANDBOX_DIR
    (sandbox / WORKTREES_DIR).mkdir(parents=True, exist_ok=True)
    return sandbox.resolve()


def _worktrees_root(repository: Path) -> Path:
    return ensure_inside(_sandbox_root(repository), WORKTREES_DIR)


def belongs_to_project(worktree: str, repository: str) -> bool:
    root = Path(repository).resolve() / PROJECT_SANDBOX_DIR / WORKTREES_DIR
    return Path(worktree).resolve().parent == root.resolve()


def prepare_project_sandbox(repository: Path) -> None:
    _sandbox_root(repository)
    exclude_path = repository / ".git" / "info" / "exclude"
    ignored_entry = f"{PROJECT_SANDBOX_DIR}/"
    contents = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
    if ignored_entry not in contents.splitlines():
        prefix = "" if not contents or contents.endswith("\n") else "\n"
        with exclude_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}{ignored_entry}\n")


def _create_task_branch(repository: Path, worktree: Path, task_id: str, description: str, base: str) -> str:
    title = description.splitlines()[0] if description else ""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:48].rstrip("-")
    preferred = f"agent/task-{slug}" if slug else f"agent/{task_id}"
    suffix = task_id.removeprefix("task-")
    for attempt in count():
        if attempt == 0:
            branch = preferred
        elif attempt == 1:
            branch = f"{preferred}-{suffix}"
        else:
            branch = f"{preferred}-{suffix}-{attempt}"
        ref = f"refs/heads/{branch}"
        if _git(repository, ["show-ref", "--verify", "--quiet", ref]).returncode == 0:
            continue
        args = ["worktree", "add", "-b", branch, str(worktree), base]
        created = _git(repository, args)
        if created.returncode == 0:
            return branch
        # Another process can create the ref after our check. Never overwrite it.
        if not worktree.exists() and _git(repository, ["show-ref", "--verify", "--quiet", ref]).returncode == 0:
            continue
        raise RuntimeError(f"Git command failed: git {' '.join(args)}\n{created.stderr.strip()}")


def create_task_worktree(repository: str, task_id: str, description: str) -> tuple[str, str, str]:
    """Return the canonical worktree path, task branch, and base commit."""
    repo = Path(repository)
    if repo.resolve(strict=True) != repo:
        raise RuntimeError("The registered checkout has changed location.")
    if any(path.resolve() != path for path in (
        repo / ".git",
        repo / ".git" / "info",
        repo / ".git" / "info" / "exclude",
        repo / PROJECT_SANDBOX_DIR,
        repo / PROJECT_SANDBOX_DIR / WORKTREES_DIR,
    )):
        raise RuntimeError("Refusing to use linked Git metadata or worktree storage.")
    if run_git(repo, ["rev-parse", "--show-toplevel"]) != repository:
        raise RuntimeError("The registered checkout has changed location.")
    prepare_project_sandbox(repo)
    worktrees_root = _worktrees_root(repo)
    worktree = worktrees_root / task_id
    if worktree.parent != worktrees_root or worktree.exists() or worktree.is_symlink():
        raise RuntimeError("The task worktree path is already in use or outside the sandbox.")
    base = run_git(repository, ["rev-parse", "HEAD"])
    branch = _create_task_branch(repo, worktree, task_id, description, base)
    canonical = worktree.resolve()
    git_root = Path(run_git(canonical, ["rev-parse", "--show-toplevel"])).resolve()
    if git_root != canonical or not canonical.is_relative_to(worktrees_root):
        raise RuntimeError("Git created a worktree outside the project sandbox.")
    return str(canonical), branch, base


def review_snapshot(worktree: str, base_commit: str | None) -> dict[str, Any]:
    """Capture the task diff, files, and canonical version without modifying its worktree."""
    return capture_worktree_review(worktree, base_commit)


def commit_if_dirty(worktree: str, message: str) -> bool:
    """Commit all task-worktree changes and report whether a commit was created."""
    run_git(worktree, ["add", "--all"])
    if _git(worktree, ["diff", "--cached", "--quiet"]).returncode == 0:
        return False
    run_git(worktree, ["commit", "-m", message])
    return True


def rebase_onto_main(worktree: str) -> bool:
    if _git(worktree, ["rebase", "main"]).returncode == 0:
        return True
    _git(worktree, ["rebase", "--abort"])
    return False


def merge_reviewed_tree(
    repository: str, workspace: Path, tree: str, task_head: str, base_commit: str, message: str
) -> str:
    """Import the verified tree as a commit and fast-forward main to that exact commit."""
    if tree == run_git(workspace, ["rev-parse", f"{task_head}^{{tree}}"]):
        commit = task_head
    else:
        config_dir = run_git(repository, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
        commit = run_git(workspace, [
            "-c", f"include.path={Path(config_dir) / 'config'}",
            "commit-tree", tree, "-p", task_head, "-m", message,
        ])
        run_git(repository, ["fetch", "--no-tags", "--no-write-fetch-head", str(workspace), commit])

    target_branch = run_git(repository, ["branch", "--show-current"])
    if target_branch != "main":
        raise RuntimeError(f"Refusing to merge: checked-out branch is {target_branch}, not main.")
    if run_git(repository, ["rev-parse", "HEAD"]) != base_commit:
        raise RuntimeError("Refusing to merge: main changed after this task started. Rebase or start a new task.")
    if run_git(repository, ["status", "--porcelain"]).strip():
        raise RuntimeError("Refusing to merge into a dirty main worktree.")
    if commit == base_commit:
        raise RuntimeError("Refusing to merge: the task has no changes to commit.")
    run_git(repository, ["merge", "--ff-only", commit])
    return commit


def _remove_worktree(repository: Path, worktree: Path) -> bool:
    if Path.cwd().resolve().is_relative_to(worktree.resolve()):
        os.chdir(repository)
    if not worktree.exists():
        return False
    _git(repository, ["worktree", "remove", "--force", str(worktree)])
    if worktree.exists():
        shutil.rmtree(worktree)
    return True


def remove_task_worktree(repository: Path, worktree: str) -> tuple[str, bool]:
    path = ensure_inside(_worktrees_root(repository), Path(worktree).name)
    removed = _remove_worktree(repository, path)
    _git(repository, ["worktree", "prune"])
    return str(path), removed


def delete_task_branch(repository: Path, branch: str, *, force: bool) -> bool:
    if _git(repository, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"]).returncode != 0:
        return False
    flag = "-D" if force else "-d"
    return _git(repository, ["branch", flag, branch]).returncode == 0


def remove_orphan_worktrees(repository: Path, active_ids: set[str]) -> list[str]:
    worktrees_root = _worktrees_root(repository)
    removed: list[str] = []
    if worktrees_root.is_dir():
        for child in sorted(worktrees_root.iterdir()):
            if child.is_dir() and child.name.startswith("task-") and child.name not in active_ids:
                _remove_worktree(repository, child)
                removed.append(child.name)
        _git(repository, ["worktree", "prune"])
    return removed
