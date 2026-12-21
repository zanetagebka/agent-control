from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_control.cli import main as cli_main
from agent_control.controller import Controller
from agent_control.review import worktree_review_fingerprint
from agent_control.worktrees import merge_reviewed_tree


def run_git(cwd: Path, args: list[str]) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


class ReviewSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdirs: list[tempfile.TemporaryDirectory[str]] = []

    def tearDown(self) -> None:
        for tmp in reversed(self._tempdirs):
            tmp.cleanup()

    def make_tempdir(self, prefix: str) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self._tempdirs.append(tmp)
        return Path(tmp.name).resolve()

    def make_repository(self) -> Path:
        repo = self.make_tempdir("review-repo-")
        run_git(repo, ["init", "-b", "main"])
        run_git(repo, ["config", "user.name", "Review Test"])
        run_git(repo, ["config", "user.email", "review@example.test"])
        (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (repo / "README.md").write_text("# Test repository\n", encoding="utf-8")
        (repo / "keep.txt").write_text("original\n", encoding="utf-8")
        run_git(repo, ["add", ".gitignore", "README.md", "keep.txt"])
        run_git(repo, ["commit", "-m", "Initial commit"])
        return repo

    def make_controller(self, *, execute_sandbox=None) -> tuple[Controller, list[tuple[str, list[str]]]]:
        calls: list[tuple[str, list[str]]] = []

        def default_fake(worktree: str, command: list[str]) -> dict[str, object]:
            calls.append((worktree, list(command)))
            return {"exitCode": 0, "output": f"ok: {' '.join(command)}"}

        controller = Controller(
            self.make_tempdir("review-ctrl-"),
            execute_sandbox=execute_sandbox or default_fake,
        )
        return controller, calls

    def test_captures_base_head_version_files_and_diff_including_new_untracked_files(self) -> None:
        controller, calls = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Add new files and edit tracked file")
        wt = Path(task["worktree"])

        (wt / "README.md").write_text("# Updated repository\n", encoding="utf-8")
        (wt / "src").mkdir()
        (wt / "src" / "new_helper.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (wt / "EMPTY.txt").write_bytes(b"")
        (wt / "scripts").mkdir()
        script = wt / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        script.chmod(0o755)
        (wt / "assets").mkdir()
        (wt / "assets" / "pixel.bin").write_bytes(b"\x00\x01\x02\xff")
        (wt / "docs").mkdir()
        (wt / "docs" / "link.md").symlink_to("../README.md")
        (wt / "docs" / "notatka ąć.txt").write_text("treść\n", encoding="utf-8")
        (wt / "ignored.log").write_text("should stay ignored\n", encoding="utf-8")

        index_before = (wt / ".git").read_text(encoding="utf-8")
        status_before = run_git(wt, ["status", "--porcelain=v1", "-uall"])

        reviewed = controller.review(task["id"])
        snap = reviewed["review"]

        self.assertEqual((wt / ".git").read_text(encoding="utf-8"), index_before)
        self.assertEqual(run_git(wt, ["status", "--porcelain=v1", "-uall"]), status_before)
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(Path(calls[0][0]).resolve(), wt)
        self.assertEqual(calls[0][1], ["python3", "-m", "unittest"])

        self.assertEqual(snap["baseCommit"], task["baseCommit"])
        self.assertEqual(snap["taskHead"], run_git(wt, ["rev-parse", "HEAD"]))
        self.assertTrue(snap["reviewVersion"].startswith("rv-"))
        self.assertTrue(snap["snapshotId"].startswith("rev-"))
        self.assertEqual(snap["verification"], "passed")
        self.assertTrue(snap["checksRun"])
        self.assertEqual(snap["errors"], [])
        self.assertEqual(snap["skippedChecks"], [])
        self.assertEqual(len(snap["checks"]), 1)
        self.assertEqual(snap["checks"][0]["status"], "passed")
        self.assertEqual(snap["checks"][0]["exitCode"], 0)

        files_by_path = {entry["path"]: entry for entry in snap["files"]}
        self.assertEqual(
            set(files_by_path),
            {
                "EMPTY.txt",
                "README.md",
                "assets/pixel.bin",
                "docs/link.md",
                "docs/notatka ąć.txt",
                "scripts/check.sh",
                "src/new_helper.py",
            },
        )
        self.assertNotIn("ignored.log", files_by_path)
        self.assertEqual(files_by_path["README.md"], {"path": "README.md", "change": "modified", "untracked": False})
        self.assertEqual(
            files_by_path["src/new_helper.py"],
            {"path": "src/new_helper.py", "change": "added", "untracked": True},
        )

        diff = snap["diff"]
        self.assertIn("Updated repository", diff)
        self.assertIn("diff --git a/src/new_helper.py b/src/new_helper.py", diff)
        self.assertIn("+def greet():", diff)
        self.assertIn("diff --git a/EMPTY.txt b/EMPTY.txt", diff)
        self.assertIn("new file mode 100755", diff)
        self.assertIn("diff --git a/assets/pixel.bin b/assets/pixel.bin", diff)
        self.assertIn("GIT binary patch", diff)
        self.assertIn("new file mode 120000", diff)
        self.assertIn("docs/notatka ąć.txt", diff)
        self.assertNotIn("ignored.log", diff)
        self.assertIn("src/new_helper.py", snap["stat"])
        self.assertIn("README.md", snap["stat"])

        inspected = controller.inspect_review(task["id"])
        assert inspected is not None
        self.assertFalse(inspected["evaluation"]["stale"])
        self.assertIsNone(inspected["evaluation"]["staleReason"])
        self.assertTrue(inspected["evaluation"]["canAccept"])
        self.assertEqual(inspected["evaluation"]["verification"], "passed")
        self.assertEqual(inspected["evaluation"]["currentReviewVersion"], snap["reviewVersion"])

    def test_review_version_changes_and_marks_snapshot_stale_after_any_worktree_change(self) -> None:
        controller, _ = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Track every worktree mutation")
        wt = Path(task["worktree"])
        untracked = wt / "draft.txt"
        untracked.write_text("v1\n", encoding="utf-8")

        first_snap = controller.review(task["id"])["review"]
        artifact_path = controller.root / "reviews" / task["id"] / f"{first_snap['snapshotId']}.json"
        self.assertTrue(artifact_path.is_file())
        original_artifact_bytes = artifact_path.read_bytes()

        # Identical worktree state produces identical version.
        self.assertEqual(
            worktree_review_fingerprint(wt, task["baseCommit"])["reviewVersion"],
            first_snap["reviewVersion"],
        )

        # 1. Modifying an untracked file by 1 byte invalidates snapshot.
        untracked.write_text("v2\n", encoding="utf-8")
        stale_1 = controller.inspect_review(task["id"])
        assert stale_1 is not None
        self.assertTrue(stale_1["evaluation"]["stale"])
        self.assertEqual(stale_1["evaluation"]["staleReason"], "worktree_changed")
        self.assertEqual(stale_1["evaluation"]["verification"], "stale")
        self.assertFalse(stale_1["evaluation"]["canAccept"])
        self.assertNotEqual(stale_1["evaluation"]["currentReviewVersion"], first_snap["reviewVersion"])
        self.assertEqual(artifact_path.read_bytes(), original_artifact_bytes)

        # 2. Capturing a second snapshot keeps the first artifact immutable.
        second_snap = controller.review(task["id"])["review"]
        self.assertNotEqual(second_snap["snapshotId"], first_snap["snapshotId"])
        self.assertNotEqual(second_snap["reviewVersion"], first_snap["reviewVersion"])
        self.assertEqual(artifact_path.read_bytes(), original_artifact_bytes)
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["stale"])
        old_inspected = controller.inspect_review(task["id"], snapshot_id=first_snap["snapshotId"])
        assert old_inspected is not None
        self.assertEqual(old_inspected["snapshot"]["reviewVersion"], first_snap["reviewVersion"])
        self.assertIn("+v1", old_inspected["snapshot"]["diff"])
        self.assertTrue(old_inspected["evaluation"]["stale"])

        # 3. Changing mode on untracked file invalidates snapshot.
        untracked.chmod(0o755)
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["stale"])
        snap_mode = controller.review(task["id"])["review"]
        self.assertNotEqual(snap_mode["reviewVersion"], second_snap["reviewVersion"])

        # 4. Adding a new empty untracked file invalidates snapshot.
        extra = wt / "brand-new.txt"
        extra.write_bytes(b"")
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["stale"])
        snap_added = controller.review(task["id"])["review"]

        # 5. Deleting an untracked file invalidates snapshot.
        extra.unlink()
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["stale"])
        self.assertEqual(
            controller.inspect_review(task["id"])["evaluation"]["currentReviewVersion"],
            snap_mode["reviewVersion"],
        )

        # 6. Staging and committing changes taskHead and invalidates snapshot.
        snap_before_commit = controller.review(task["id"])["review"]
        run_git(wt, ["add", "draft.txt"])
        run_git(wt, ["commit", "-m", "Commit draft"])
        after_commit = controller.inspect_review(task["id"])
        assert after_commit is not None
        self.assertTrue(after_commit["evaluation"]["stale"])
        self.assertEqual(after_commit["evaluation"]["staleReason"], "worktree_changed")
        self.assertNotEqual(after_commit["evaluation"]["currentTaskHead"], snap_before_commit["taskHead"])

        # 7. Advancing main invalidates a fresh snapshot with base_branch_changed.
        fresh_after_commit = controller.review(task["id"])["review"]
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["stale"])
        (repo / "main-only.txt").write_text("main moved\n", encoding="utf-8")
        run_git(repo, ["add", "main-only.txt"])
        run_git(repo, ["commit", "-m", "Advance main"])
        base_stale = controller.inspect_review(task["id"])
        assert base_stale is not None
        self.assertTrue(base_stale["evaluation"]["stale"])
        self.assertEqual(base_stale["evaluation"]["staleReason"], "base_branch_changed")
        self.assertFalse(base_stale["evaluation"]["canAccept"])
        self.assertEqual(base_stale["snapshot"]["reviewVersion"], fresh_after_commit["reviewVersion"])

    def test_runs_only_configured_offline_checks_and_records_skipped_and_errors(self) -> None:
        repo = self.make_repository()
        (repo / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8")
        run_git(repo, ["add", "package.json"])
        run_git(repo, ["commit", "-m", "Add package.json"])

        # Unconfigured project: review MUST NOT guess npm test or python3 --version.
        controller, calls = self.make_controller()
        controller.attach_repository(repo)
        task = controller.start_task("Unconfigured project review")
        (Path(task["worktree"]) / "note.txt").write_text("hello\n", encoding="utf-8")

        unconfigured = controller.review(task["id"])["review"]
        self.assertEqual(calls, [])
        self.assertFalse(unconfigured["checksRun"])
        self.assertEqual(unconfigured["checks"], [])
        self.assertEqual(unconfigured["verification"], "skipped")
        self.assertEqual(len(unconfigured["skippedChecks"]), 1)
        self.assertIn("No offline checks are configured", unconfigured["skippedChecks"][0]["reason"])

        # Explicit multi-check configuration: enabled pass, enabled fail, enabled error, disabled skipped.
        def selective_sandbox(worktree: str, command: list[str]) -> dict[str, object]:
            calls.append((worktree, list(command)))
            if command == ["pytest", "-q"]:
                return {"exitCode": 2, "output": "1 failed"}
            if command == ["broken-tool"]:
                raise OSError("Docker daemon is unavailable")
            return {"exitCode": 0, "output": "all green"}

        controller.execute_sandbox = selective_sandbox
        controller.setup_project(
            checks=[
                {"name": "lint", "command": ["ruff", "check"], "enabled": True},
                {"name": "unit", "command": ["pytest", "-q"], "enabled": True},
                {"name": "typecheck", "command": ["broken-tool"], "enabled": True},
                {
                    "name": "e2e",
                    "command": ["npx", "playwright", "test"],
                    "enabled": False,
                    "skipReason": "Requires browser outside offline sandbox.",
                },
            ]
        )

        # When run_checks=False on configured project, nothing runs and verification is not_run (blocks acceptance).
        diff_only = controller.review(task["id"], run_checks=False)["review"]
        self.assertEqual(calls, [])
        self.assertEqual(diff_only["verification"], "not_run")
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["canAccept"])

        # Full review runs ONLY enabled configured checks and records failures, errors, and skipped checks.
        full = controller.review(task["id"])["review"]
        self.assertEqual(
            [cmd for _, cmd in calls],
            [["ruff", "check"], ["pytest", "-q"], ["broken-tool"]],
        )
        self.assertEqual(full["verification"], "failed")
        self.assertEqual([item["status"] for item in full["checks"]], ["passed", "failed", "error"])
        self.assertEqual(full["checks"][1]["exitCode"], 2)
        self.assertIsNone(full["checks"][2]["exitCode"])
        self.assertIn("Docker daemon is unavailable", full["checks"][2]["error"])
        self.assertEqual(len(full["errors"]), 2)
        self.assertEqual(
            full["skippedChecks"],
            [
                {
                    "name": "e2e",
                    "command": ["npx", "playwright", "test"],
                    "reason": "Requires browser outside offline sandbox.",
                }
            ],
        )
        inspected = controller.inspect_review(task["id"])
        assert inspected is not None
        self.assertFalse(inspected["evaluation"]["stale"])
        self.assertFalse(inspected["evaluation"]["canAccept"])
        self.assertIn("One or more configured offline checks failed.", inspected["evaluation"]["acceptanceBlockers"])

    def test_worktree_edit_during_offline_checks_invalidates_snapshot_and_blocks_acceptance(self) -> None:
        repo = self.make_repository()
        live_wt_holder: list[Path] = []
        observed_in_sandbox: list[str] = []
        mutations = 0

        def mutating_sandbox(worktree: str, _command: list[str]) -> dict[str, object]:
            nonlocal mutations
            mutations += 1
            observed_in_sandbox.append((Path(worktree) / "README.md").read_text(encoding="utf-8"))
            # Writing test artifacts inside the sandbox check workspace must never dirty live worktree.
            (Path(worktree) / f"sandbox-temp-{mutations}.tmp").write_text("temp\n", encoding="utf-8")
            # Simulate an external edit in the live worktree while checks run.
            (live_wt_holder[0] / "mutated-mid-check.txt").write_text(
                f"changed mid-run {mutations}\n", encoding="utf-8"
            )
            return {"exitCode": 0, "output": "passed on old files"}

        controller, _ = self.make_controller(execute_sandbox=mutating_sandbox)
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Detect mid-check mutation")
        wt = Path(task["worktree"])
        live_wt_holder.append(wt)

        with self.assertRaisesRegex(RuntimeError, "worktree changed while checks were running"):
            controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        (wt / "sandbox-temp-1.tmp").unlink(missing_ok=True)

        reviewed = controller.review(task["id"])["review"]
        self.assertFalse((wt / "sandbox-temp-2.tmp").exists())
        self.assertEqual(reviewed["verification"], "stale")
        self.assertIn("The worktree changed while offline checks were running.", reviewed["errors"])
        inspected = controller.inspect_review(task["id"])
        assert inspected is not None
        self.assertTrue(inspected["evaluation"]["stale"])
        self.assertFalse(inspected["evaluation"]["canAccept"])

    def test_offline_checks_run_on_frozen_snapshot_immune_to_transient_live_edits(self) -> None:
        repo = self.make_repository()
        live_wt_holder: list[Path] = []
        seen_contents: list[str] = []

        def check_frozen_copy(workspace: str, _command: list[str]) -> dict[str, object]:
            self.assertFalse((Path(workspace) / ".git").exists())
            live_readme = live_wt_holder[0] / "README.md"
            original = live_readme.read_text(encoding="utf-8")
            # Edit live worktree mid-check and then revert it before returning.
            live_readme.write_text("# Transient live edit\n", encoding="utf-8")
            seen_contents.append((Path(workspace) / "README.md").read_text(encoding="utf-8"))
            (Path(workspace) / "check-scratch.txt").write_text("temp output\n", encoding="utf-8")
            live_readme.write_text(original, encoding="utf-8")
            return {"exitCode": 0, "output": "ok"}

        controller, _ = self.make_controller(execute_sandbox=check_frozen_copy)
        controller.setup_project(
            repo,
            checks=[
                {"name": "first", "command": ["check-1"], "enabled": True},
                {"name": "second", "command": ["check-2"], "enabled": True},
            ],
        )
        task = controller.start_task("Freeze snapshot for checks")
        wt = Path(task["worktree"])
        live_wt_holder.append(wt)
        (wt / "README.md").write_text("# Frozen version\n", encoding="utf-8")

        snap = controller.review(task["id"])["review"]
        self.assertEqual(seen_contents, ["# Frozen version\n", "# Frozen version\n"])
        self.assertEqual(snap["verification"], "passed")
        self.assertIn("# Frozen version", snap["diff"])
        self.assertFalse((wt / "check-scratch.txt").exists())
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["stale"])

    def test_docker_review_mounts_task_files_without_git_metadata(self) -> None:
        repo = self.make_repository()
        controller = Controller(self.make_tempdir("review-ctrl-"))
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Verify the Docker review mount")
        worktree = Path(task["worktree"])
        (worktree / "new.txt").write_text("New task content\n")

        fake_bin = self.make_tempdir("review-bin-")
        docker = fake_bin / "docker"
        docker.write_text(
            """#!/bin/sh
set -eu
mounts=0
for arg in "$@"; do
  case "$arg" in
    type=bind,source=*,target=/workspace,readonly)
      mounts=$((mounts + 1))
      source=${arg#type=bind,source=}
      source=${source%,target=/workspace,readonly}
      test -f "$source/.gitignore"
      test "$(cat "$source/new.txt")" = "New task content"
      test -z "$(find "$source" -name .git -print)"
      ;;
    type=bind,*) exit 1 ;;
  esac
done
test "$mounts" -eq 1
echo "Mounted task files only"
""",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}):
            snapshot = controller.review(task["id"])["review"]
            rejected = subprocess.run(
                ["sh", str(Path(__file__).resolve().parents[1] / "docker" / "run-sandbox.sh"),
                 str(worktree), "--review-snapshot", "--", "python3", "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(snapshot["verification"], "passed", snapshot["checks"])
        self.assertEqual(snapshot["checks"][0]["output"].strip(), "Mounted task files only")
        self.assertEqual(rejected.returncode, 65)
        self.assertIn("review snapshot containing Git metadata", rejected.stderr)

    def test_quick_ok_and_accept_and_merge_refuse_merge_after_post_check_edit(self) -> None:
        controller, _ = self.make_controller()
        controller.execute_cleanup = lambda *_: {"removedContainers": []}
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Refuse merge after edit")
        wt = Path(task["worktree"])
        (wt / "README.md").write_text("# Verified content\n", encoding="utf-8")

        checked = controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        self.assertEqual(checked["status"], "awaiting_approval")

        # Edit tracked file AFTER passing sandbox check -> agc ok / quick_ok MUST refuse to merge.
        (wt / "README.md").write_text("# Unverified edit after tests\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "worktree changed after offline checks ran"):
            controller.quick_ok(task["id"])
        self.assertEqual(run_git(repo, ["rev-list", "--count", "main"]), "1")
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Test repository\n")
        self.assertEqual(controller.get(task["id"])["status"], "awaiting_approval")

        # CLI `agc ok` must also fail and leave main untouched.
        stderr = io.StringIO()
        stdout = io.StringIO()
        with (
            patch.dict(os.environ, {"AGENT_CONTROL_HOME": str(controller.root)}),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            rc = cli_main(["ok", task["id"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("worktree changed after offline checks ran", stderr.getvalue())
        self.assertEqual(run_git(repo, ["rev-list", "--count", "main"]), "1")
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Test repository\n")

        # Adding an untracked file after reverting README also blocks accept_and_merge.
        (wt / "README.md").write_text("# Verified content\n", encoding="utf-8")
        (wt / "sneaky.txt").write_text("untested\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "worktree changed after offline checks ran"):
            controller.accept_and_merge(task["id"])
        self.assertEqual(run_git(repo, ["rev-list", "--count", "main"]), "1")

    def test_changing_configured_checks_invalidates_existing_review_snapshot_and_blocks_acceptance(self) -> None:
        controller, calls = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(
            repo,
            checks=[{"name": "lint", "command": ["ruff", "check"], "enabled": True}],
        )
        task = controller.start_task("Invalidate when checks config changes")
        wt = Path(task["worktree"])
        (wt / "feature.py").write_text("x = 1\n", encoding="utf-8")

        controller.sandbox(task["id"], ["ruff", "check"])
        first_snap = controller.review(task["id"])["review"]
        self.assertEqual(first_snap["verification"], "passed")
        self.assertTrue(first_snap["checksConfigVersion"].startswith("cc-"))
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["stale"])
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["canAccept"])

        # Add a new required offline check without touching any files or commits.
        controller.setup_project(
            checks=[
                {"name": "lint", "command": ["ruff", "check"], "enabled": True},
                {"name": "unit", "command": ["pytest", "-q"], "enabled": True},
            ]
        )
        inspected = controller.inspect_review(task["id"])
        assert inspected is not None
        self.assertTrue(inspected["evaluation"]["stale"])
        self.assertEqual(inspected["evaluation"]["staleReason"], "checks_config_changed")
        self.assertEqual(inspected["evaluation"]["verification"], "stale")
        self.assertFalse(inspected["evaluation"]["canAccept"])
        self.assertNotEqual(
            inspected["evaluation"]["checksConfigVersion"],
            inspected["evaluation"]["currentChecksConfigVersion"],
        )

        with self.assertRaisesRegex(RuntimeError, "configured offline checks changed"):
            controller.approve(task["id"])
        with self.assertRaisesRegex(RuntimeError, "configured offline checks changed"):
            controller.accept_and_merge(task["id"])

        # Re-running review executes both checks and restores freshness.
        calls.clear()
        refreshed = controller.review(task["id"])["review"]
        self.assertEqual([cmd for _, cmd in calls], [["ruff", "check"], ["pytest", "-q"]])
        self.assertEqual(refreshed["verification"], "passed")
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["stale"])
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["canAccept"])

    def test_quick_ok_requires_all_configured_checks_and_skips_disabled_checks(self) -> None:
        observations = []
        failing = True

        def execute(workspace: str, cmd: list[str]) -> dict[str, object]:
            observations.append((Path(workspace), cmd, (Path(workspace) / "README.md").read_text()))
            return {"exitCode": int(failing and cmd == ["unit"])}

        controller, _ = self.make_controller(execute_sandbox=execute)
        controller.execute_cleanup = lambda *_: {"removedContainers": []}
        repo = self.make_repository()
        controller.setup_project(repo, test_command="legacy", checks=[
            {"name": "lint", "command": ["lint"]},
            {"name": "unit", "command": ["unit"]},
            {"name": "online", "command": ["online"], "enabled": False},
        ])
        task = controller.start_task("Run every required check")
        wt = Path(task["worktree"])
        (wt / "README.md").write_text("Reviewed content\n")

        with self.assertRaisesRegex(RuntimeError, "offline checks failed"):
            controller.quick_ok(task["id"])
        self.assertEqual(run_git(repo, ["rev-parse", "main"]), task["baseCommit"])
        self.assertFalse(controller.inspect_review(task["id"])["evaluation"]["canAccept"])
        self.assertEqual([cmd for _, cmd, _ in observations], [["lint"], ["unit"]])
        self.assertTrue(all(path != wt and text == "Reviewed content\n" for path, _, text in observations))

        observations.clear()
        failing = False
        controller.sandbox(task["id"], ["lint"])
        self.assertEqual([cmd for _, cmd, _ in observations], [["lint"], ["unit"]])
        self.assertEqual(controller.quick_ok(task["id"])["status"], "merged")

    def test_merge_uses_reviewed_tree_when_editor_saves_after_verification(self) -> None:
        controller, _ = self.make_controller()
        controller.execute_cleanup = lambda *_: {"removedContainers": []}
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Merge exactly what was reviewed")
        wt = Path(task["worktree"])
        (wt / "README.md").write_text("Before review\n")
        controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        (wt / "README.md").write_text("Reviewed content\n")
        snapshot = controller.review(task["id"])["review"]
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["canAccept"])

        def merge_after_editor_save(*args):
            (wt / "README.md").write_text("Later editor save\n")
            return merge_reviewed_tree(*args)

        with patch("agent_control.controller.merge_reviewed_tree", side_effect=merge_after_editor_save):
            merged = controller.accept_and_merge(task["id"])
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(run_git(repo, ["rev-parse", "main^{tree}"]), snapshot["mergeTree"])
        self.assertEqual((repo / "README.md").read_text(), "Reviewed content\n")
        controller.cleanup_finished()
        self.assertEqual((wt / "README.md").read_text(), "Later editor save\n")

    def test_review_version_is_independent_of_git_diff_presentation(self) -> None:
        controller, _ = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Keep the version independent of Git presentation")
        wt = Path(task["worktree"])
        (wt / "README.md").write_text("Staged content\n")
        run_git(wt, ["add", "README.md"])
        (wt / "README.md").write_text("Reviewed content\n")
        (wt / "new.txt").write_text("Untracked content\n")

        version = controller.review(task["id"])["review"]["reviewVersion"]
        run_git(repo, ["config", "diff.mnemonicPrefix", "true"])
        run_git(repo, ["config", "diff.algorithm", "histogram"])
        self.assertTrue(controller.inspect_review(task["id"])["evaluation"]["canAccept"])
        rerun = controller.review(task["id"])["review"]
        self.assertEqual(rerun["verification"], "passed")
        self.assertEqual(rerun["reviewVersion"], version)
        self.assertEqual(controller.approve(task["id"])["status"], "accepted")

    def test_cli_diff_and_unverified_review_preserve_existing_verified_snapshot(self) -> None:
        controller, _ = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Viewing diff must not downgrade verified snapshot")
        wt = Path(task["worktree"])
        (wt / "new_file.py").write_text("ANSWER = 42\n", encoding="utf-8")

        controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        verified = controller.review(task["id"])["review"]
        self.assertEqual(verified["verification"], "passed")
        snapshots_before = list((controller.root / "reviews" / task["id"]).glob("rev-*.json"))

        out = io.StringIO()
        with patch.dict(os.environ, {"AGENT_CONTROL_HOME": str(controller.root)}), redirect_stdout(out):
            rc = cli_main(["diff", task["id"]])
        self.assertEqual(rc, 0)
        self.assertIn("+ANSWER = 42", out.getvalue())

        # `agc diff` must not overwrite task["review"] or create an extra snapshot artifact.
        after_diff = controller.get(task["id"])["review"]
        self.assertEqual(after_diff["snapshotId"], verified["snapshotId"])
        self.assertEqual(after_diff["verification"], "passed")
        self.assertEqual(list((controller.root / "reviews" / task["id"]).glob("rev-*.json")), snapshots_before)

        # Even direct controller.review(run_checks=False) keeps the verified snapshot for the same version.
        preserved = controller.review(task["id"], run_checks=False)["review"]
        self.assertEqual(preserved["snapshotId"], verified["snapshotId"])
        self.assertEqual(preserved["verification"], "passed")

        # Approval still succeeds because the verified snapshot was preserved.
        approved = controller.approve(task["id"])
        self.assertEqual(approved["status"], "accepted")

    def test_failed_or_stale_checks_block_approve(self) -> None:
        controller, _ = self.make_controller()
        repo = self.make_repository()
        controller.setup_project(repo, test_command="python3 -m unittest")
        task = controller.start_task("Gate approval on fresh passing checks")
        wt = Path(task["worktree"])
        (wt / "feature.py").write_text("value = 1\n", encoding="utf-8")

        controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        controller.review(task["id"])

        # Editing the worktree after checks invalidates both sandbox and review -> approve blocked.
        (wt / "feature.py").write_text("value = 2\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "changed after offline checks ran"):
            controller.approve(task["id"])

        # Re-running checks on fresh state, then failing review check -> approve blocked.
        controller.request_changes(task["id"], "Re-verify")
        controller.resume(task["id"])
        controller.sandbox(task["id"], ["python3", "-m", "unittest"])
        controller.execute_sandbox = lambda _wt, _cmd: {"exitCode": 1, "output": "boom"}
        controller.review(task["id"])
        with self.assertRaisesRegex(RuntimeError, "offline checks failed"):
            controller.approve(task["id"])

        # Passing fresh review check allows approve.
        controller.execute_sandbox = lambda _wt, _cmd: {"exitCode": 0, "output": "ok"}
        controller.review(task["id"])
        approved = controller.approve(task["id"])
        self.assertEqual(approved["status"], "accepted")

    def test_git_rm_and_recreate_untracked_file_is_captured_without_duplication(self) -> None:
        controller, _ = self.make_controller()
        repo = self.make_repository()
        controller.attach_repository(repo)
        task = controller.start_task("Replace tracked file with untracked file")
        wt = Path(task["worktree"])
        run_git(wt, ["rm", "keep.txt"])
        (wt / "keep.txt").write_text("replacement\n", encoding="utf-8")

        snap = controller.review(task["id"])["review"]
        self.assertEqual(snap["files"], [{"path": "keep.txt", "change": "modified", "untracked": True}])
        self.assertIn("-original", snap["diff"])
        self.assertIn("+replacement", snap["diff"])
