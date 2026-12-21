"""Immutable review snapshots, canonical worktree versions, and staleness checks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

MAX_DIFF_CHARS = 2_000_000
REVIEW_SNAPSHOT_ID_RE = re.compile(r"rev-[0-9a-f]{32}")
_HASH_CHUNK_BYTES = 65_536

_CHANGE_KINDS = {
    "A": "added",
    "M": "modified",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "T": "type_changed",
}

_STALE_MESSAGES = {
    "worktree_missing": "The task worktree is no longer available.",
    "base_commit_changed": "The task base commit changed after this review snapshot was captured.",
    "worktree_changed": "The worktree changed after offline checks ran or this review snapshot was captured.",
    "base_branch_changed": "The review base is stale because main changed after the snapshot was captured.",
    "checks_config_changed": "The configured offline checks changed after this review snapshot was captured.",
    "worktree_changed_during_checks": "The worktree changed while offline checks were running.",
    "missing_review_tree": "This review snapshot needs to be refreshed before acceptance.",
    "missing_review_version": "This review snapshot predates immutable review versioning.",
}


def _git_raw(
    cwd: str | Path, args: list[str], *, data: bytes | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(cwd), "--no-optional-locks", "-c", "core.quotePath=false", *args],
        input=data,
        stdin=subprocess.DEVNULL if data is None else None,
        env=env,
        capture_output=True,
        check=False,
    )


def _run_git_bytes(
    cwd: str | Path,
    args: list[str],
    *,
    allowed_codes: tuple[int, ...] = (0,),
    data: bytes | None = None,
    env: dict[str, str] | None = None,
) -> bytes:
    completed = _git_raw(cwd, args, data=data, env=env)
    if completed.returncode not in allowed_codes:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Git command failed: git {' '.join(args)}\n{stderr}")
    return completed.stdout


def _decode_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _has_symlink_parent(worktree: Path, rel_path: str) -> bool:
    return any((worktree / parent).is_symlink() for parent in Path(rel_path).parents)


def _hash_workspace_entry(worktree: Path, rel_path: str) -> bytes:
    if _has_symlink_parent(worktree, rel_path):
        return b"missing"
    full_path = worktree / rel_path
    try:
        info = os.lstat(full_path)
    except (FileNotFoundError, NotADirectoryError):
        return b"missing"
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        target = os.fsencode(os.readlink(full_path))
        return b"120000:" + hashlib.sha256(target).hexdigest().encode("ascii")
    if stat.S_ISREG(mode):
        git_mode = b"100755:" if (mode & 0o111) else b"100644:"
        digest = hashlib.sha256()
        with full_path.open("rb") as handle:
            while chunk := handle.read(_HASH_CHUNK_BYTES):
                digest.update(chunk)
        return git_mode + digest.hexdigest().encode("ascii")
    return f"other:{oct(mode)}".encode("ascii")


def _untracked_paths(worktree: str | Path) -> list[str]:
    raw = _run_git_bytes(worktree, ["ls-files", "--others", "--exclude-standard", "-z"])
    paths = [entry.decode("utf-8", errors="surrogateescape") for entry in raw.split(b"\x00") if entry]
    return sorted(paths)


def _parse_name_status(raw: bytes) -> list[dict[str, Any]]:
    tokens = raw.split(b"\x00")
    entries: list[dict[str, Any]] = []
    index = 0
    total = len(tokens)
    while index < total:
        status_bytes = tokens[index]
        if not status_bytes:
            index += 1
            continue
        status_code = status_bytes.decode("ascii", errors="replace")
        kind_char = status_code[:1]
        change = _CHANGE_KINDS.get(kind_char, "modified")
        if kind_char in {"R", "C"} and index + 2 < total:
            previous_path = tokens[index + 1].decode("utf-8", errors="replace")
            path = tokens[index + 2].decode("utf-8", errors="replace")
            entries.append(
                {
                    "path": path,
                    "change": change,
                    "untracked": False,
                    "previousPath": previous_path,
                }
            )
            index += 3
        elif index + 1 < total:
            path = tokens[index + 1].decode("utf-8", errors="replace")
            entries.append({"path": path, "change": change, "untracked": False})
            index += 2
        else:
            break
    return entries


def _compute_review_version(
    worktree: Path,
    base_commit: str | None,
    task_head: str,
    index_entries: bytes,
    untracked: list[str],
) -> str:
    digest = hashlib.sha256()

    def feed(label: bytes, payload: bytes) -> None:
        digest.update(label)
        digest.update(b":")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b":")
        digest.update(payload)
        digest.update(b"\n")

    feed(b"format", b"review-version-v2")
    feed(b"base", (base_commit or "").encode("utf-8"))
    feed(b"head", task_head.encode("utf-8"))
    feed(b"index", index_entries)
    for paths, label in ((_index_paths(index_entries), b"tracked"), (untracked, b"untracked")):
        for rel_path in paths:
            feed(label, os.fsencode(rel_path))
            feed(b"entry", _hash_workspace_entry(worktree, rel_path))
    return f"rv-{digest.hexdigest()}"


def worktree_review_fingerprint(worktree: str | Path, base_commit: str | None) -> dict[str, Any]:
    """Compute canonical version identifiers without modifying the worktree or Git index."""
    wt = Path(worktree).resolve()
    resolved_base = (
        _decode_text(_run_git_bytes(wt, ["rev-parse", "--verify", f"{base_commit}^{{commit}}"])).strip()
        if base_commit
        else None
    )
    task_head = _decode_text(_run_git_bytes(wt, ["rev-parse", "HEAD"])).strip()
    index_entries = _index_entries(wt)
    review_version = _compute_review_version(wt, resolved_base, task_head, index_entries, _untracked_paths(wt))
    return {
        "baseCommit": resolved_base,
        "taskHead": task_head,
        "reviewVersion": review_version,
    }


def _untracked_file_diff(worktree: Path, rel_path: str) -> str:
    raw = _run_git_bytes(
        worktree,
        ["diff", "--no-ext-diff", "--binary", "--no-index", "--", "/dev/null", rel_path],
        allowed_codes=(0, 1),
    )
    return _decode_text(raw).rstrip("\n")


def _untracked_stat_line(worktree: Path, rel_path: str) -> str:
    raw = _run_git_bytes(
        worktree,
        ["diff", "--no-ext-diff", "--numstat", "--no-index", "-z", "--", "/dev/null", rel_path],
        allowed_codes=(0, 1),
    )
    first = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    parts = first.split("\t")
    added = parts[0] if parts else "0"
    if added == "-":
        return f" {rel_path} | Bin (new file)"
    try:
        count = int(added)
    except ValueError:
        return f" {rel_path} | (new file)"
    pluses = "+" * min(count, 40)
    return f" {rel_path} | {count} {pluses}".rstrip()


def _index_entries(worktree: Path) -> bytes:
    return _run_git_bytes(worktree, ["ls-files", "--stage", "-z"])


def _index_paths(entries: bytes) -> list[str]:
    return sorted({os.fsdecode(entry.split(b"\t", 1)[1]) for entry in entries.split(b"\0") if entry})


def _copy_workspace_entry(src: Path, dst: Path) -> None:
    try:
        info = os.lstat(src)
    except (FileNotFoundError, NotADirectoryError):
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    if stat.S_ISLNK(info.st_mode):
        os.symlink(os.readlink(src), dst)
    elif stat.S_ISREG(info.st_mode):
        shutil.copyfile(src, dst)
        os.chmod(dst, stat.S_IMODE(info.st_mode))


@contextmanager
def materialize_review_workspace(
    worktree: str | Path, base_commit: str | None
) -> Iterator[tuple[Path, Path, str | None]]:
    """Freeze a worktree into an isolated Git checkout plus a separate scratch directory."""
    wt = Path(worktree).resolve()
    resolved_base = (
        _decode_text(_run_git_bytes(wt, ["rev-parse", "--verify", f"{base_commit}^{{commit}}"])).strip()
        if base_commit
        else None
    )
    task_head = _decode_text(_run_git_bytes(wt, ["rev-parse", "HEAD"])).strip()
    common_git_raw = _decode_text(_run_git_bytes(wt, ["rev-parse", "--git-common-dir"])).rstrip("\n")
    common_git = Path(common_git_raw)
    if not common_git.is_absolute():
        common_git = (wt / common_git).resolve()
    index_entries = _index_entries(wt)
    tracked = _index_paths(index_entries)
    untracked = _untracked_paths(wt)

    with TemporaryDirectory(prefix="agc-review-snapshot-") as temp_root:
        temp_path = Path(temp_root).resolve()
        frozen_dir = temp_path / "workspace"
        scratch_dir = temp_path / "scratch"
        scratch_dir.mkdir(mode=0o700)

        cloned = subprocess.run(
            ["git", "clone", "--quiet", "--local", "--no-hardlinks", "--no-checkout", str(wt), str(frozen_dir)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        if cloned.returncode != 0:
            stderr = cloned.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Failed to freeze review workspace:\n{stderr}")

        if resolved_base and _git_raw(frozen_dir, ["cat-file", "-e", f"{resolved_base}^{{commit}}"]).returncode != 0:
            _run_git_bytes(frozen_dir, ["fetch", "--quiet", str(wt), resolved_base])

        _run_git_bytes(frozen_dir, ["update-ref", "--no-deref", "HEAD", task_head])
        _run_git_bytes(frozen_dir, ["read-tree", "--empty"])
        _run_git_bytes(frozen_dir, ["update-index", "-z", "--index-info"], data=index_entries)

        src_exclude = common_git / "info" / "exclude"
        if src_exclude.is_file():
            dst_exclude = frozen_dir / ".git" / "info" / "exclude"
            dst_exclude.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_exclude, dst_exclude)

        for rel_path in sorted(set(tracked) | set(untracked)):
            if not _has_symlink_parent(wt, rel_path):
                _copy_workspace_entry(wt / rel_path, frozen_dir / rel_path)

        yield frozen_dir, scratch_dir, resolved_base


def capture_frozen_workspace_review(frozen_dir: str | Path, resolved_base: str | None) -> dict[str, Any]:
    """Capture review version, file list, stat, and diff from an already frozen workspace."""
    wt = Path(frozen_dir).resolve()
    task_head = _decode_text(_run_git_bytes(wt, ["rev-parse", "HEAD"])).strip()
    status_short = _decode_text(_run_git_bytes(wt, ["status", "--short", "--untracked-files=all"])).strip()
    tracked_diff_raw = (
        _run_git_bytes(wt, ["diff", "--no-ext-diff", "--binary", resolved_base]) if resolved_base else b""
    )
    tracked_stat = (
        _decode_text(_run_git_bytes(wt, ["diff", "--no-ext-diff", "--stat", resolved_base])).strip()
        if resolved_base
        else ""
    )
    tracked_files = (
        _parse_name_status(_run_git_bytes(wt, ["diff", "--no-ext-diff", "--name-status", "-z", resolved_base]))
        if resolved_base
        else []
    )
    untracked = _untracked_paths(wt)

    review_version = _compute_review_version(wt, resolved_base, task_head, _index_entries(wt), untracked)

    files_by_path: dict[str, dict[str, Any]] = {}
    for entry in tracked_files:
        files_by_path[entry["path"]] = entry
    for rel_path in untracked:
        existing = files_by_path.get(rel_path)
        if existing is None:
            files_by_path[rel_path] = {"path": rel_path, "change": "added", "untracked": True}
        elif existing["change"] == "deleted":
            files_by_path[rel_path] = {"path": rel_path, "change": "modified", "untracked": True}
    files = [files_by_path[path] for path in sorted(files_by_path)]

    diff_sections: list[str] = []
    tracked_diff_text = _decode_text(tracked_diff_raw).rstrip("\n")
    if tracked_diff_text:
        diff_sections.append(tracked_diff_text)
    for rel_path in untracked:
        section = _untracked_file_diff(wt, rel_path)
        if section:
            diff_sections.append(section)
    full_diff = "\n".join(diff_sections)
    diff_truncated = len(full_diff) > MAX_DIFF_CHARS
    diff_text = full_diff[:MAX_DIFF_CHARS] if diff_truncated else full_diff

    stat_sections: list[str] = []
    if tracked_stat:
        stat_sections.append(tracked_stat)
    for rel_path in untracked:
        stat_sections.append(_untracked_stat_line(wt, rel_path))
    stat_text = "\n".join(stat_sections).strip()

    return {
        "baseCommit": resolved_base,
        "taskHead": task_head,
        "reviewVersion": review_version,
        "files": files,
        "status": status_short,
        "stat": stat_text,
        "diff": diff_text,
        "diffTruncated": diff_truncated,
    }


def review_merge_tree(workspace: Path, scratch: Path) -> str:
    """Stage the frozen files in a separate index to identify exactly what can be merged."""
    merge_index = scratch / "merge-index"
    shutil.copyfile(workspace / ".git" / "index", merge_index)
    env = {**os.environ, "GIT_INDEX_FILE": str(merge_index)}
    _run_git_bytes(workspace, ["add", "--all"], env=env)
    return _decode_text(_run_git_bytes(workspace, ["write-tree"], env=env)).strip()


def capture_worktree_review(worktree: str | Path, base_commit: str | None) -> dict[str, Any]:
    """Capture a complete, consistent Git review snapshot from a frozen copy of the worktree."""
    with materialize_review_workspace(worktree, base_commit) as (frozen_dir, _scratch_dir, resolved_base):
        return capture_frozen_workspace_review(frozen_dir, resolved_base)


def normalize_checks_config(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate explicit project offline-check definitions."""
    if not isinstance(checks, list):
        raise ValueError("Project checks must be a list of check definitions.")
    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for entry in checks:
        if not isinstance(entry, dict):
            raise ValueError("Each project check must be a mapping.")
        raw_name = entry.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("Each project check requires a non-empty name.")
        name = raw_name.strip()
        if name.casefold() in seen_names:
            raise ValueError(f"Duplicate project check name: {name}")
        seen_names.add(name.casefold())
        raw_command = entry.get("command")
        if (
            not isinstance(raw_command, list)
            or not raw_command
            or not all(isinstance(arg, str) and arg != "" for arg in raw_command)
        ):
            raise ValueError(f"Project check '{name}' requires a non-empty command list.")
        enabled = entry.get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError(f"Project check '{name}' enabled flag must be a boolean.")
        skip_reason = entry.get("skipReason")
        if skip_reason is not None and not isinstance(skip_reason, str):
            raise ValueError(f"Project check '{name}' skipReason must be a string.")
        normalized.append(
            {
                "name": name,
                "command": list(raw_command),
                "enabled": enabled,
                "skipReason": skip_reason.strip() if isinstance(skip_reason, str) and skip_reason.strip() else None,
            }
        )
    return normalized


def resolve_configured_checks(
    project_config: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (runnable_checks, skipped_checks) strictly from project configuration."""
    if not isinstance(project_config, dict) or not project_config:
        return [], [
            {
                "name": "tests",
                "command": None,
                "reason": "No offline checks are configured for this project.",
            }
        ]

    if "checks" in project_config and project_config["checks"] is not None:
        configured_checks = normalize_checks_config(project_config["checks"])
        if not configured_checks:
            return [], [
                {
                    "name": "tests",
                    "command": None,
                    "reason": "No offline checks are configured for this project.",
                }
            ]
        runnable: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for check in configured_checks:
            if check["enabled"]:
                runnable.append({"name": check["name"], "command": list(check["command"])})
            else:
                skipped.append(
                    {
                        "name": check["name"],
                        "command": list(check["command"]),
                        "reason": check["skipReason"] or "Check is disabled in project configuration.",
                    }
                )
        return runnable, skipped

    test_command = project_config.get("testCommand")
    if isinstance(test_command, list) and test_command and all(isinstance(arg, str) and arg for arg in test_command):
        return [{"name": "tests", "command": list(test_command)}], []

    return [], [
        {
            "name": "tests",
            "command": None,
            "reason": "No offline checks are configured for this project.",
        }
    ]


def checks_config_version(project_config: dict[str, Any] | None) -> str:
    """Compute a stable hash of the project's configured offline checks."""
    runnable, skipped = resolve_configured_checks(project_config)
    payload = json.dumps(
        {
            "format": "checks-config-v1",
            "runnable": [{"name": item["name"], "command": list(item["command"])} for item in runnable],
            "skipped": [
                {
                    "name": item["name"],
                    "command": list(item["command"]) if isinstance(item.get("command"), list) else None,
                    "reason": str(item.get("reason") or ""),
                }
                for item in skipped
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"cc-{hashlib.sha256(payload).hexdigest()[:32]}"


def _main_branch_head(repository: str | Path | None) -> str | None:
    if not repository or not Path(repository).is_dir():
        return None
    completed = _git_raw(repository, ["rev-parse", "--verify", "--quiet", "refs/heads/main"])
    if completed.returncode != 0:
        return None
    return _decode_text(completed.stdout).strip() or None


def evaluate_review_snapshot(
    snapshot: dict[str, Any],
    *,
    worktree: str | Path | None,
    base_commit: str | None,
    repository: str | Path | None = None,
    project_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate live staleness and acceptance eligibility without mutating the snapshot."""
    snapshot_version = snapshot.get("reviewVersion")
    snapshot_base = snapshot.get("baseCommit")
    snapshot_checks_version = snapshot.get("checksConfigVersion")
    current_checks_version = checks_config_version(project_config)
    snapshot_verification = str(snapshot.get("verification") or "not_run")

    stale = False
    stale_reason: str | None = None
    current_version: str | None = None
    current_base: str | None = base_commit
    current_head: str | None = None

    if not snapshot_version:
        stale = True
        stale_reason = "missing_review_version"
    elif not snapshot.get("mergeTree"):
        stale = True
        stale_reason = "missing_review_tree"
    elif not worktree or not Path(worktree).is_dir():
        stale = True
        stale_reason = "worktree_missing"
    else:
        try:
            live = worktree_review_fingerprint(worktree, base_commit)
        except (OSError, RuntimeError):
            stale = True
            stale_reason = "worktree_missing"
        else:
            current_version = live["reviewVersion"]
            current_base = live["baseCommit"]
            current_head = live["taskHead"]
            if snapshot_base != current_base:
                stale = True
                stale_reason = "base_commit_changed"
            elif current_version != snapshot_version:
                stale = True
                stale_reason = "worktree_changed"

    if not stale and snapshot_base:
        main_head = _main_branch_head(repository)
        if main_head is not None and main_head != snapshot_base:
            stale = True
            stale_reason = "base_branch_changed"

    if not stale and snapshot_checks_version != current_checks_version:
        stale = True
        stale_reason = "checks_config_changed"

    if snapshot_verification == "stale":
        stale = True
        stale_reason = stale_reason or "worktree_changed_during_checks"

    blockers: list[str] = []
    if stale:
        blockers.append(_STALE_MESSAGES.get(stale_reason or "", "The review snapshot is stale."))
    if snapshot_verification == "failed":
        blockers.append("One or more configured offline checks failed.")
    elif snapshot_verification == "not_run":
        blockers.append("Configured offline checks have not been run for this review version.")
    elif snapshot_verification == "stale" and stale_reason != "worktree_changed_during_checks":
        blockers.append(_STALE_MESSAGES["worktree_changed_during_checks"])

    effective_verification = "stale" if stale else snapshot_verification
    can_accept = (not stale) and (snapshot_verification in {"passed", "skipped"}) and (not blockers)

    return {
        "stale": stale,
        "staleReason": stale_reason,
        "currentReviewVersion": current_version,
        "currentBaseCommit": current_base,
        "currentTaskHead": current_head,
        "checksConfigVersion": snapshot_checks_version,
        "currentChecksConfigVersion": current_checks_version,
        "snapshotVerification": snapshot_verification,
        "verification": effective_verification,
        "canAccept": can_accept,
        "acceptanceBlockers": blockers,
    }


def format_review_api_payload(
    project_id: str,
    local_task_id: str,
    snapshot: dict[str, Any],
    evaluation: dict[str, Any],
) -> dict[str, Any]:
    """Serialize an immutable snapshot and its live staleness check without host paths."""
    files = [
        {
            "path": entry["path"],
            "change": entry["change"],
            "untracked": bool(entry.get("untracked", False)),
            **({"previous_path": entry["previousPath"]} if entry.get("previousPath") else {}),
        }
        for entry in (snapshot.get("files") or [])
    ]
    checks = [
        {
            "name": item["name"],
            "command": list(item.get("command") or []),
            "status": item["status"],
            "exit_code": item.get("exitCode"),
            "output": str(item.get("output") or ""),
            "error": item.get("error"),
            "started_at": item.get("startedAt"),
            "completed_at": item.get("completedAt"),
        }
        for item in (snapshot.get("checks") or [])
    ]
    skipped_checks = [
        {
            "name": item["name"],
            "command": list(item["command"]) if isinstance(item.get("command"), list) else None,
            "reason": str(item.get("reason") or ""),
        }
        for item in (snapshot.get("skippedChecks") or [])
    ]
    return {
        "task_id": f"{project_id}:{local_task_id}",
        "project_id": project_id,
        "snapshot_id": snapshot.get("snapshotId"),
        "created_at": snapshot.get("createdAt"),
        "review_version": snapshot.get("reviewVersion"),
        "current_review_version": evaluation["currentReviewVersion"],
        "checks_config_version": evaluation["checksConfigVersion"],
        "current_checks_config_version": evaluation["currentChecksConfigVersion"],
        "base_commit": snapshot.get("baseCommit"),
        "task_head": snapshot.get("taskHead"),
        "stale": evaluation["stale"],
        "stale_reason": evaluation["staleReason"],
        "verification": evaluation["verification"],
        "snapshot_verification": evaluation["snapshotVerification"],
        "can_accept": evaluation["canAccept"],
        "acceptance_blockers": list(evaluation["acceptanceBlockers"]),
        "files": files,
        "status": str(snapshot.get("status") or ""),
        "stat": str(snapshot.get("stat") or ""),
        "diff": str(snapshot.get("diff") or ""),
        "diff_truncated": bool(snapshot.get("diffTruncated", False)),
        "checks_run": bool(snapshot.get("checksRun", False)),
        "checks": checks,
        "skipped_checks": skipped_checks,
        "errors": list(snapshot.get("errors") or []),
    }
