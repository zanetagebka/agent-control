import os
import subprocess
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from urllib.parse import quote
from uuid import uuid4

from agent_control.projects import ProjectRegistry
from agent_control.web_password import PASSWORD_FILE, PasswordHash
from agent_control.web_sessions import (
    LOGIN_ATTEMPTS,
    LOGIN_WINDOW_SECONDS,
    REMEMBERED_SESSION_SECONDS,
    SESSION_COOKIE,
    SESSION_SECONDS,
    LoginThrottled,
    OwnerSessions,
)


ORIGIN = "https://agent-control.example.test"
PASSWORD = " a long test password z lewym odstępem "
PASSWORD_HASH = PasswordHash.from_password(PASSWORD)


class OwnerSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_password_hash_survives_reload_and_can_be_replaced(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            PASSWORD_HASH.save(root)
            stored = root / PASSWORD_FILE
            self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(PASSWORD, stored.read_text())
            loaded = PasswordHash.load(root)
            self.assertTrue(loaded.verify(PASSWORD))
            self.assertFalse(loaded.verify(PASSWORD.strip()))

            replacement = "another local test password"
            PasswordHash.from_password(replacement).save(root)
            loaded = PasswordHash.load(root)
            self.assertTrue(loaded.verify(replacement))
            self.assertFalse(loaded.verify(PASSWORD))
            self.assertEqual(list(root.iterdir()), [stored])

    def test_session_rotation_expiry_and_logout(self) -> None:
        sessions = OwnerSessions(PASSWORD_HASH, self.root)
        with patch("agent_control.web_sessions.monotonic", return_value=100) as clock:
            self.assertIsNone(sessions.login("wrong", None))
            first = sessions.login(PASSWORD, None)
            self.assertTrue(sessions.valid(first))
            second = sessions.login(PASSWORD, first)
            self.assertFalse(sessions.valid(first))
            self.assertTrue(sessions.valid(second))
            sessions.logout(second)
            self.assertFalse(sessions.valid(second))
            expiring = sessions.login(PASSWORD, None)
            clock.return_value += SESSION_SECONDS
            self.assertFalse(sessions.valid(expiring))

    def test_failed_password_attempts_temporarily_throttle_login(self) -> None:
        sessions = OwnerSessions(PASSWORD_HASH, self.root)
        with patch("agent_control.web_sessions.monotonic", return_value=100) as clock:
            for _ in range(LOGIN_ATTEMPTS):
                self.assertIsNone(sessions.login("wrong", None))
            with self.assertRaises(LoginThrottled):
                sessions.login(PASSWORD, None)
            clock.return_value += LOGIN_WINDOW_SECONDS
            self.assertTrue(sessions.valid(sessions.login(PASSWORD, None)))

    def test_remembered_session_has_fixed_expiry_and_is_bound_to_the_password(self) -> None:
        sessions = OwnerSessions(PASSWORD_HASH, self.root)
        with patch("agent_control.web_sessions.time", return_value=100) as clock:
            remembered = sessions.login(PASSWORD, None, remember=True)
            regular = sessions.login(PASSWORD, None)
            stored = self.root / "web-sessions.json"
            self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(remembered, stored.read_text())
            reopened = OwnerSessions(PASSWORD_HASH, self.root)
            self.assertFalse(reopened.valid(regular))
            self.assertTrue(reopened.valid(remembered))
            replacement = PasswordHash.from_password(PASSWORD)
            self.assertFalse(OwnerSessions(replacement, self.root).valid(remembered))
            clock.return_value += REMEMBERED_SESSION_SECONDS - 1
            self.assertTrue(reopened.valid(remembered))
            clock.return_value += 1
            self.assertFalse(reopened.valid(remembered))

    def test_signing_in_again_revokes_the_previous_remembered_session(self) -> None:
        sessions = OwnerSessions(PASSWORD_HASH, self.root)
        first = sessions.login(PASSWORD, None, remember=True)
        second = sessions.login(PASSWORD, first, remember=True)
        self.assertFalse(sessions.valid(first))
        sessions.login(PASSWORD, second)
        self.assertFalse(sessions.valid(second))


@unittest.skipUnless(find_spec("fastapi") and find_spec("httpx"), "Requires the optional web-test dependencies")
class WebReadApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        directory = TemporaryDirectory(prefix="agc-web-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.state = root / "state"
        registry = ProjectRegistry(self.state)
        self.project_ids = {}
        for name in ("project-a", "project-b"):
            repository = root / name
            subprocess.run(["git", "init", "-q", "-b", "main", str(repository)], check=True)
            controller = registry.attach(repository)
            task = controller.create(f"Task for {name}")
            self.assertEqual(task["id"], "task-0001")
            self.project_ids[name] = controller.project_id

        client = TestClient(create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH), base_url=ORIGIN)
        self.addCleanup(client.close)
        self.client = client

    def test_signin_reads_projects_and_tasks_without_disclosing_host_paths(self) -> None:
        unauthorized = self.client.get("/api/v1/projects")
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unauthorized.json()["error"]["code"], "session_required")
        self.assertEqual(unauthorized.headers["Cache-Control"], "no-store")

        login = self.client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        self.assertEqual(login.status_code, 200)
        cookie = login.headers["set-cookie"]
        for attribute in (SESSION_COOKIE, "HttpOnly", "Secure", "SameSite=strict"):
            self.assertIn(attribute, cookie)

        response = self.client.get("/api/v1/projects")
        projects = response.json()["projects"]
        self.assertEqual({project["name"] for project in projects}, {"project-a", "project-b"})
        self.assertTrue(all(set(project) == {"project_id", "name"} for project in projects))
        task_ids = []
        for project in projects:
            path = f"/api/v1/projects/{project['project_id']}/tasks"
            items = self.client.get(path, params={"status": "queued"}).json()["tasks"]
            self.assertEqual(len(items), 1)
            task_id = items[0]["task_id"]
            task_ids.append(task_id)
            self.assertEqual(self.client.get(f"/api/v1/tasks/{task_id}").json(), items[0])
            self.assertEqual(self.client.get(path, params={"status": "active"}).json()["tasks"], [])
        self.assertNotEqual(*task_ids)
        self.assertEqual(self.client.get("/api/v1/tasks/task-0001").status_code, 404)
        self.assertEqual(self.client.post(f"/api/v1/projects/{projects[0]['project_id']}/tasks").status_code, 405)

    def test_review_snapshot_api_exposes_version_new_files_checks_and_staleness_without_host_paths(self) -> None:
        project_id = self.project_ids["project-a"]
        registry = ProjectRegistry(self.state)
        controller = registry.get(project_id)
        repo = Path(controller.load()["repository"])
        (repo / "README.md").write_text("# Project A\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Web Test", "-c", "user.email=web@example.invalid",
             "commit", "-qm", "Initial commit"],
            check=True,
        )
        controller.setup_project(test_command="python3 -m unittest")
        controller.execute_sandbox = lambda _wt, _cmd: {"exitCode": 0, "output": "Ran 1 test\nOK"}
        task = controller.start_task("Review me from mobile")
        task_api_id = f"{project_id}:{task['id']}"
        review_path = f"/api/v1/tasks/{task_api_id}/review"

        self.assertEqual(self.client.get(review_path).status_code, 401)
        login = self.client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        self.assertEqual(login.status_code, 200)

        before = self.client.get(f"/api/v1/tasks/{task_api_id}").json()
        self.assertIsNone(before["review_version"])
        missing = self.client.get(review_path)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "review_not_found")

        wt = Path(task["worktree"])
        (wt / "README.md").write_text("# Project A updated\n", encoding="utf-8")
        (wt / "new_feature.py").write_text("VALUE = 42\n", encoding="utf-8")
        reviewed = controller.review(task["id"])
        first_snapshot_id = reviewed["review"]["snapshotId"]
        first_version = reviewed["review"]["reviewVersion"]

        task_after = self.client.get(f"/api/v1/tasks/{task_api_id}").json()
        self.assertEqual(task_after["review_version"], first_version)

        response = self.client.get(review_path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn(str(self.state), response.text)
        self.assertNotIn(str(repo), response.text)
        payload = response.json()
        self.assertEqual(payload["task_id"], task_api_id)
        self.assertEqual(payload["snapshot_id"], first_snapshot_id)
        self.assertEqual(payload["review_version"], first_version)
        self.assertEqual(payload["current_review_version"], first_version)
        self.assertEqual(payload["base_commit"], task["baseCommit"])
        self.assertFalse(payload["stale"])
        self.assertIsNone(payload["stale_reason"])
        self.assertEqual(payload["verification"], "passed")
        self.assertTrue(payload["can_accept"])
        self.assertEqual(payload["acceptance_blockers"], [])
        self.assertEqual(
            payload["files"],
            [
                {"path": "README.md", "change": "modified", "untracked": False},
                {"path": "new_feature.py", "change": "added", "untracked": True},
            ],
        )
        self.assertIn("+VALUE = 42", payload["diff"])
        self.assertEqual(len(payload["checks"]), 1)
        self.assertEqual(payload["checks"][0]["status"], "passed")
        self.assertEqual(payload["skipped_checks"], [])
        self.assertEqual(payload["errors"], [])

        # Modifying the worktree immediately marks the snapshot stale on read without running checks.
        (wt / "new_feature.py").write_text("VALUE = 43\n", encoding="utf-8")
        stale = self.client.get(review_path)
        self.assertEqual(stale.status_code, 200)
        stale_payload = stale.json()
        self.assertEqual(stale_payload["review_version"], first_version)
        self.assertNotEqual(stale_payload["current_review_version"], first_version)
        self.assertTrue(stale_payload["stale"])
        self.assertEqual(stale_payload["stale_reason"], "worktree_changed")
        self.assertEqual(stale_payload["verification"], "stale")
        self.assertEqual(stale_payload["snapshot_verification"], "passed")
        self.assertFalse(stale_payload["can_accept"])

        # A newer snapshot preserves the older immutable snapshot under its snapshot_id.
        second = controller.review(task["id"])["review"]
        archived = self.client.get(review_path, params={"snapshot_id": first_snapshot_id})
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json()["review_version"], first_version)
        self.assertIn("+VALUE = 42", archived.json()["diff"])
        self.assertTrue(archived.json()["stale"])
        latest = self.client.get(review_path).json()
        self.assertEqual(latest["snapshot_id"], second["snapshotId"])
        self.assertFalse(latest["stale"])
        self.assertEqual(self.client.get(review_path, params={"snapshot_id": "../secret"}).status_code, 404)

    def test_review_endpoint_enforces_approved_working_folder_scope(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        base = self.state.parent
        allowed_dir = base / "approved"
        outside_dir = base / "restricted"
        repo_inside = allowed_dir / "repo-inside"
        repo_outside = outside_dir / "repo-outside"
        for repo in (repo_inside, repo_outside):
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=Scope Test", "-c", "user.email=scope@example.invalid",
                 "commit", "-qm", "Initial"],
                check=True,
            )

        registry = ProjectRegistry(self.state)
        ctrl_in = registry.attach(repo_inside)
        ctrl_out = registry.attach(repo_outside)
        ctrl_in.setup_project(test_command="python3 -m unittest")
        ctrl_out.setup_project(test_command="python3 -m unittest")
        ctrl_in.execute_sandbox = lambda _wt, _cmd: {"exitCode": 0, "output": "ok"}
        ctrl_out.execute_sandbox = lambda _wt, _cmd: {"exitCode": 0, "output": "secret check output"}

        task_in = ctrl_in.start_task("Inside approved folder")
        task_out = ctrl_out.start_task("Outside approved folder")
        (Path(task_in["worktree"]) / "inside.txt").write_text("allowed diff\n", encoding="utf-8")
        (Path(task_out["worktree"]) / "secret.txt").write_text("private diff\n", encoding="utf-8")
        ctrl_in.review(task_in["id"])
        ctrl_out.review(task_out["id"])

        app = create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, working_folder=allowed_dir)
        with TestClient(app, base_url=ORIGIN) as client:
            login = client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
            self.assertEqual(login.status_code, 200)

            ok = client.get(f"/api/v1/tasks/{ctrl_in.project_id}:{task_in['id']}/review")
            self.assertEqual(ok.status_code, 200, ok.text)
            self.assertIn("allowed diff", ok.json()["diff"])

            blocked = client.get(f"/api/v1/tasks/{ctrl_out.project_id}:{task_out['id']}/review")
            self.assertEqual(blocked.status_code, 409)
            self.assertEqual(blocked.json()["error"]["code"], "project_unavailable")
            self.assertNotIn("private diff", blocked.text)
            self.assertNotIn("secret check output", blocked.text)
            self.assertNotIn("secret.txt", blocked.text)

    def test_session_mutations_require_the_configured_origin(self) -> None:
        path = "/api/v1/session"
        body = {"password": PASSWORD}
        self.assertEqual(self.client.post(path, json=body).status_code, 403)
        self.assertEqual(self.client.post(path, json=body, headers={"Origin": "https://other.example.test"}).status_code, 403)
        headers = {"Origin": ORIGIN}
        self.assertEqual(self.client.post(path, json={"password": "wrong"}, headers=headers).status_code, 401)
        self.assertEqual(self.client.post(path, json=body, headers=headers).status_code, 200)
        self.assertEqual(self.client.delete(path).status_code, 403)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 401)

    def test_cached_login_form_accepts_only_the_current_password(self) -> None:
        path = "/api/v1/session"
        headers = {"Origin": ORIGIN}
        old_code = self.client.post(path, json={"access_code": "a" * 64}, headers=headers)
        self.assertEqual(old_code.status_code, 401)
        self.assertEqual(old_code.json()["error"]["code"], "invalid_password")

        cached_form = self.client.post(path, json={"access_code": PASSWORD}, headers=headers)
        self.assertEqual(cached_form.status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_remember_me_cookie_survives_api_restart_and_logout_revokes_it(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        path = "/api/v1/session"
        origin = {"Origin": ORIGIN}
        body = {"password": PASSWORD}
        default = self.client.post(path, json=body, headers=origin)
        self.assertIn(f"Max-Age={SESSION_SECONDS}", default.headers["set-cookie"])
        invalid = self.client.post(path, json={**body, "remember": "true"}, headers=origin)
        self.assertEqual(invalid.status_code, 422)
        remembered = self.client.post(path, json={**body, "remember": True}, headers=origin)
        self.assertEqual(remembered.status_code, 200)
        self.assertIn(f"Max-Age={REMEMBERED_SESSION_SECONDS}", remembered.headers["set-cookie"])
        cookie = {"Cookie": f"{SESSION_COOKIE}={self.client.cookies[SESSION_COOKIE]}"}

        restarted = create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH)
        with TestClient(restarted, base_url=ORIGIN) as reopened:
            self.assertEqual(reopened.get(path, headers=cookie).status_code, 200)
            self.assertEqual(reopened.delete(path, headers={**cookie, **origin}).status_code, 204)
        self.assertEqual(self.client.get(path, headers=cookie).status_code, 401)

    def test_project_read_api_cannot_select_or_register_a_host_folder(self) -> None:
        repository = self.state.parent / "unregistered-repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repository)], check=True)
        login = self.client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        self.assertEqual(login.status_code, 200)
        registry_before = (self.state / "projects.json").read_bytes()

        encoded_path = quote(str(repository), safe="")
        for project_id in ("p-" + "0" * 32, encoded_path):
            with self.subTest(project_id=project_id):
                result = self.client.get(f"/api/v1/projects/{project_id}/tasks")
                self.assertEqual(result.status_code, 404)
                self.assertNotIn(str(repository), result.text)

        registration = self.client.post("/api/v1/projects", json={"path": str(repository)})
        self.assertEqual(registration.status_code, 405)
        self.assertEqual((self.state / "projects.json").read_bytes(), registry_before)
        self.assertFalse((repository / ".agent-sandbox").exists())

    def test_phone_codex_connection_requires_owner_origin_and_private_project(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        origin = {"Origin": ORIGIN}
        project_id = self.project_ids["project-a"]
        path = f"/api/v1/projects/{project_id}/codex-connection"
        app = create_app(
            self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, working_folder=self.state.parent,
            remote_codex_sign_in=True,
        )
        with (
            TestClient(app, base_url=ORIGIN) as client,
            patch("agent_control.web_codex_login.CodexDeviceLogin.start", new_callable=AsyncMock) as start,
        ):
            start.return_value = {"status": "connecting", "challenge": {"code": "TEST-1234"}}
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
            self.assertEqual(client.get(path).json()["status"], "sign_in_required")
            self.assertEqual(client.post(path, json={"private_project": True}).status_code, 403)
            self.assertEqual(client.post(path, headers=origin, json={"private_project": False}).status_code, 422)
            self.assertEqual(client.post(path.replace(project_id, "missing"), headers=origin,
                                         json={"private_project": True}).status_code, 404)
            start.assert_not_awaited()
            self.assertEqual(client.post(path, headers=origin, json={"private_project": True}).status_code, 200)
            start.assert_awaited_once()
            other = path.replace(project_id, self.project_ids["project-b"])
            self.assertEqual(client.get(other).json(), {"status": "sign_in_required", "error": None})

    def test_project_picker_registers_a_dirty_checkout_without_following_symlinks(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        parent = self.state.parent
        allowed = parent / "development"
        repository = allowed / "sites" / "website"
        repository.mkdir(parents=True)
        outside = parent / "private"
        outside.mkdir()
        for checkout in (repository, outside):
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
        readme = repository / "README.md"
        readme.write_text("Committed version", encoding="utf-8")
        git = ["git", "-C", str(repository)]
        subprocess.run([*git, "add", "README.md"], check=True)
        subprocess.run(
            [*git, "-c", "user.name=Picker Test", "-c", "user.email=picker@example.invalid",
             "commit", "-qm", "Initial"], check=True,
        )
        readme.write_text("Local edit", encoding="utf-8")
        (repository / "untracked.txt").write_text("Local draft", encoding="utf-8")
        (allowed / "linked-private").symlink_to(outside, target_is_directory=True)
        (allowed / "linked-website").symlink_to(repository, target_is_directory=True)
        linked_metadata = allowed / "linked-metadata"
        linked_metadata.mkdir()
        (linked_metadata / ".git").symlink_to(outside / ".git", target_is_directory=True)

        app = create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, working_folder=allowed)
        with TestClient(app, base_url=ORIGIN) as client:
            folders = "/api/v1/project-folders"
            projects = "/api/v1/projects"
            self.assertEqual(client.get(folders).status_code, 401)
            self.assertEqual(client.post(projects, json={"path": "sites/website"}).status_code, 401)
            headers = {"Origin": ORIGIN}
            login = client.post("/api/v1/session", json={"password": PASSWORD}, headers=headers)
            self.assertEqual(login.status_code, 200)
            self.assertEqual(client.get(folders).json()["folders"], ["linked-metadata", "sites"])
            self.assertFalse(client.get(folders, params={"path": "linked-metadata"}).json()["is_repository"])
            for path in ("../private", str(outside), "linked-private", "linked-website", "sites/website/.git"):
                with self.subTest(path=path):
                    self.assertIn(client.get(folders, params={"path": path}).status_code, {400, 404})
                    self.assertIn(client.post(projects, json={"path": path}, headers=headers).status_code, {400, 404})

            choice = {"path": "sites/website"}
            self.assertEqual(client.post(projects, json=choice).status_code, 403)
            selected = client.get(folders, params=choice).json()
            self.assertTrue(selected["is_repository"])
            self.assertEqual(selected["parent"], "sites")
            added = client.post(projects, json=choice, headers=headers)
            self.assertEqual(added.status_code, 200, added.text)
            self.assertEqual(set(added.json()), {"project_id", "name"})
            self.assertEqual(client.post(projects, json=choice, headers=headers).json(), added.json())

        self.assertEqual(readme.read_text(), "Local edit")
        self.assertFalse((repository / ".agent-sandbox").exists())
        registry = ProjectRegistry(self.state)
        controller = registry.get(added.json()["project_id"])
        task = controller.create("Check the registered project")
        controller.plan(task["id"])
        worktree = Path(controller.run(task["id"])["worktree"])
        self.assertEqual((worktree / "README.md").read_text(), "Committed version")
        self.assertFalse((worktree / "untracked.txt").exists())
        self.assertEqual(readme.read_text(), "Local edit")

    def test_pwa_public_shell_does_not_change_api_session_requirement(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        pwa = self.state.parent / "dist"
        (pwa / "assets").mkdir(parents=True)
        (pwa / "icons").mkdir()
        (pwa / "index.html").write_text("<html>Agent Control</html>", encoding="utf-8")
        (pwa / "manifest.webmanifest").write_text("{}", encoding="utf-8")
        (pwa / "sw.js").write_text("// service worker", encoding="utf-8")
        (pwa / "assets" / "index.js").write_text("// application", encoding="utf-8")
        (pwa / ".env").write_text("private", encoding="utf-8")

        with TestClient(create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, pwa_directory=pwa),
                        base_url=ORIGIN) as client:
            self.assertEqual(client.get("/").text, "<html>Agent Control</html>")
            self.assertEqual(client.get("/index.html").status_code, 200)
            self.assertEqual(client.get("/manifest.webmanifest").headers["content-type"], "application/manifest+json")
            self.assertEqual(client.get("/sw.js").headers["cache-control"], "no-store")
            self.assertEqual(client.get("/assets/index.js").status_code, 200)
            self.assertEqual(client.get("/.env").status_code, 404)
            self.assertEqual(client.get("/api/v1/projects").status_code, 401)
            self.assertEqual(client.get("/api/v1/tasks/unknown:task-0001/events").status_code, 401)

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL dependencies")
    def test_agent_permissions_require_owner_origin_and_supported_boolean_toggles(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.postgres import IdempotencyConflict, PermissionsVersionMismatch
        from agent_control.web import create_app

        agent = {"agent_id": "agent-a", "adapter": "codex", "permissions_version": 1, "permissions": {}}
        with patch("agent_control.postgres_agents.PostgresAgentStore") as store_type:
            client = TestClient(create_app(
                self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="test",
            ), base_url=ORIGIN)
        self.addCleanup(client.close)
        store = store_type.return_value
        store.list_agents.return_value = [agent]
        store.get_agent.return_value = agent
        store.update_permissions.return_value = 2
        path = "/api/v1/agents/agent-a/permissions"
        body = {"expected_version": 1, "changes": {"worktree_write": True}}
        headers = {"Origin": ORIGIN, "Idempotency-Key": "save"}
        self.assertEqual(client.get("/api/v1/agents").status_code, 401)
        self.assertEqual(client.patch(path, json=body, headers=headers).status_code, 401)
        self.assertEqual(client.post("/api/v1/session", json={"password": PASSWORD}, headers=headers).status_code, 200)

        listed = client.get("/api/v1/agents").json()["agents"]
        self.assertEqual(client.get(path).json(), listed[0])
        self.assertEqual(listed[0]["permissions"]["worktree_write"], {
            "enabled": False, "available": True, "default": False,
        })
        self.assertFalse(listed[0]["permissions"]["unrestricted_network"]["available"])
        self.assertEqual(client.patch(path, json=body, headers={"Idempotency-Key": "save"}).status_code, 403)
        self.assertEqual(client.patch(path, json=body, headers={"Origin": ORIGIN}).status_code, 400)
        bad_toggle = {**body, "changes": {"worktree_write": "true"}}
        self.assertEqual(client.patch(path, json=bad_toggle, headers=headers).status_code, 422)
        for key in ("unrestricted_network", "unknown"):
            result = client.patch(path, json={**body, "changes": {key: True}}, headers=headers)
            self.assertEqual(result.status_code, 422)
            self.assertEqual(result.json()["error"]["code"], "permission_unsupported")
        store.update_permissions.assert_not_called()

        self.assertEqual(client.patch(path, json=body, headers=headers).json(), {
            "permissions_version": 2, "applies_to": "new_runs",
        })
        store.update_permissions.assert_called_once_with("agent-a", 1, {"worktree_write": True}, idempotency_key="save")
        for exception, code in (
            (PermissionsVersionMismatch, "permissions_version_mismatch"),
            (IdempotencyConflict, "idempotency_conflict"),
        ):
            store.update_permissions.side_effect = exception
            result = client.patch(path, json=body, headers=headers)
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json()["error"]["code"], code)

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_starts_an_existing_codex_task_from_its_details(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        project = ProjectRegistry(self.state).get(project_id)
        task = project.create("Read the test README", agent="codex")
        path = f"/api/v1/tasks/{project_id}:{task['id']}"
        origin = {"Origin": ORIGIN}
        app = create_app(
            self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused",
            working_folder=self.state.parent, host_id="mac-a",
        )
        run = {"run_id": "run-one", "state": "queued", "host_id": "mac-a"}
        with (
            TestClient(app, base_url=ORIGIN) as client,
            patch("agent_control.postgres_runs.PostgresRunStore.latest_task_runs") as latest,
            patch("agent_control.postgres_runs.PostgresRunStore.enqueue_run", return_value=run) as enqueue,
            patch("agent_control.postgres_runs.PostgresRunStore.get_run", return_value=run),
        ):
            self.assertEqual(client.post(f"{path}/start", headers=origin).status_code, 401)
            self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
            self.assertEqual(client.post(f"{path}/start").status_code, 403)
            latest.return_value = {}
            self.assertTrue(client.get(path).json()["can_start"])
            start = client.post(f"{path}/start", headers=origin)
            self.assertEqual(start.status_code, 202, start.text)
            latest.return_value = {task["id"]: "run-one"}
            self.assertEqual(client.post(f"{path}/start", headers=origin).json(), start.json())
            self.assertFalse(client.get(path).json()["can_start"])
            enqueue.assert_called_once()

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_closes_and_removes_task_without_hiding_an_active_run(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        path = f"/api/v1/tasks/{project_id}:task-0001"
        origin = {"Origin": ORIGIN}
        app = create_app(
            self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused",
            working_folder=self.state.parent, host_id="mac-a",
        )
        with (
            TestClient(app, base_url=ORIGIN) as client,
            patch("agent_control.postgres_runs.PostgresRunStore.latest_task_runs", return_value={}),
            patch("agent_control.postgres_runs.PostgresRunStore.request_task_setup_stop",
                  side_effect=[RuntimeError("A run is active."), None, None]),
            patch("agent_control.postgres_runs.PostgresRunStore.cancel_pending_task_runs") as cancel,
        ):
            self.assertEqual(client.delete(path, headers=origin).status_code, 401)
            self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
            self.assertEqual(client.delete(path).status_code, 403)
            self.assertEqual(client.post(f"{path}/close", headers=origin).status_code, 409)
            self.assertEqual(client.get(path).json()["status"], "queued")
            cancel.assert_not_called()
            self.assertEqual(client.post(f"{path}/close", headers=origin).status_code, 204)
            self.assertEqual(client.get(path).json()["status"], "closed")
            self.assertEqual(client.post(f"{path}/reopen", headers=origin).status_code, 204)
            self.assertEqual(client.get(path).json()["status"], "queued")
            self.assertEqual(client.delete(path, headers=origin).status_code, 204)
            self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(client.post(f"{path}/reopen", headers=origin).status_code, 404)
            self.assertEqual(client.get(f"/api/v1/projects/{project_id}/tasks").json()["tasks"], [])
            cancel.assert_called_with(project_id, "task-0001")

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_submits_a_task_with_attachments_and_retries_the_same_draft(self) -> None:
        from fastapi.testclient import TestClient
        from psycopg import OperationalError

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        path = f"/api/v1/projects/{project_id}/tasks"
        origin = {"Origin": ORIGIN}
        headers = {**origin, "Idempotency-Key": "task-form-1"}
        form = {
            "description": "Use the attached note",
            "attachments": [{"name": "note.txt", "content": "aGVsbG8="}],
        }
        app = create_app(
            self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused",
            working_folder=self.state.parent, host_id="mac-a",
        )
        with (
            TestClient(app, base_url=ORIGIN) as client,
            patch("agent_control.postgres_runs.PostgresRunStore.enqueue_run") as enqueue,
        ):
            self.assertEqual(client.post(path, headers=headers, json=form).status_code, 401)
            self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
            self.assertEqual(client.post(path, json=form).status_code, 403)
            self.assertEqual(client.post(path, headers=origin, json=form).status_code, 400)
            for name in ("../note.txt", "other\\note.txt"):
                unsafe = {**form, "attachments": [{"name": name, "content": "aGVsbG8="}]}
                self.assertEqual(client.post(path, headers=headers, json=unsafe).status_code, 422)
            with patch("agent_control.web_tasks.MAX_REQUEST_BYTES", 10):
                self.assertEqual(client.post(path, headers=headers, json=form).status_code, 413)
            enqueue.assert_not_called()
            enqueue.side_effect = [
                OperationalError("temporary failure"),
                {"run_id": "run-one", "state": "queued"},
                {"run_id": "run-one", "state": "queued"},
            ]
            self.assertEqual(client.post(path, headers=headers, json=form).status_code, 503)
            created = client.post(path, headers=headers, json=form)
            self.assertEqual(created.status_code, 202, created.text)
            self.assertEqual(client.post(path, headers=headers, json=form).json(), created.json())
            changed = {**form, "attachments": [{"name": "note.txt", "content": "d29ybGQ="}]}
            self.assertEqual(client.post(path, headers=headers, json=changed).status_code, 409)
            project = ProjectRegistry(self.state).get(project_id)
            managed = [task for task in project.list() if task.get("submissionFingerprint")]
            self.assertEqual([task["id"] for task in managed], [created.json()["task_id"].partition(":")[2]])
            self.assertEqual(enqueue.call_count, 3)
            self.assertEqual(enqueue.call_args.kwargs["attachments"], {"note.txt": b"hello"})
            self.assertEqual(enqueue.call_args.kwargs["host_id"], "mac-a")

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_saves_a_task_and_attachments_before_queuing_it_on_explicit_start(self) -> None:
        from fastapi.testclient import TestClient
        from psycopg import OperationalError

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        path = f"/api/v1/projects/{project_id}/tasks"
        origin = {"Origin": ORIGIN}
        headers = {**origin, "Idempotency-Key": "save-for-later"}
        form = {
            "description": "Review the attached note",
            "start": False,
            "attachments": [{"name": "note.txt", "content": "aGVsbG8="}],
        }
        app = create_app(
            self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused",
            working_folder=self.state.parent, host_id="mac-a",
        )
        with (
            TestClient(app, base_url=ORIGIN) as client,
            patch("agent_control.postgres_runs.PostgresRunStore.latest_task_runs", return_value={}),
            patch("agent_control.postgres_runs.PostgresRunStore.enqueue_run",
                  return_value={"run_id": "run-one", "state": "queued"}) as enqueue,
            patch("agent_control.postgres_task_attachments.PostgresTaskAttachmentStore.save",
                  side_effect=[OperationalError("temporary failure"), None]) as save,
            patch("agent_control.postgres_task_attachments.PostgresTaskAttachmentStore.read",
                  return_value={"note.txt": b"hello"}) as read,
        ):
            self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
            self.assertEqual(client.post(path, headers=headers, json=form).status_code, 503)
            self.assertFalse(any(task["description"] == form["description"] for task in client.get(path).json()["tasks"]))
            created = client.post(path, headers=headers, json=form)
            self.assertEqual(created.status_code, 202, created.text)
            saved = created.json()
            self.assertIsNone(saved["run_id"])
            self.assertEqual(saved["state"], "saved")
            self.assertEqual(client.post(path, headers=headers, json=form).json(), saved)
            self.assertEqual(client.post(path, headers=headers, json={**form, "start": True}).status_code, 409)
            enqueue.assert_not_called()
            local_id = saved["task_id"].partition(":")[2]
            save.assert_called_with(project_id, local_id, {"note.txt": b"hello"})
            self.assertEqual(save.call_count, 2)
            details = f"/api/v1/tasks/{saved['task_id']}"
            task = client.get(details).json()
            self.assertTrue(task["can_start"])
            self.assertEqual(task["status"], "saved")
            self.assertEqual(client.get(path, params={"status": "saved"}).json()["tasks"], [task])
            self.assertEqual(client.post(f"{details}/start", headers=origin).status_code, 202)
            read.assert_called_once_with(project_id, local_id)
            enqueue.assert_called_once()
            self.assertEqual(enqueue.call_args.kwargs["attachments"], {"note.txt": b"hello"})

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_sessions_queue_only_explicit_same_project_messages_and_replay_retries(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        other_id = self.project_ids["project-b"]
        origin = {"Origin": ORIGIN}
        key = {**origin, "Idempotency-Key": "open-session"}
        start = f"/api/v1/projects/{project_id}/sessions"
        with (
            patch("agent_control.postgres_conversations.PostgresConversationStore") as sessions,
            patch("agent_control.postgres_runs.PostgresRunStore.find_request", return_value=None) as request,
            patch("agent_control.postgres_runs.PostgresRunStore.has_pending_task_run", return_value=False) as pending,
            patch("agent_control.postgres_runs.PostgresRunStore.latest_task_runs", return_value={}),
            patch("agent_control.postgres_runs.PostgresRunStore.enqueue_run",
                  return_value={"run_id": "new-run", "state": "queued"}) as enqueue,
        ):
            app = create_app(
                self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused",
                working_folder=self.state.parent, host_id="mac-a",
            )
            store = sessions.return_value
            project = ProjectRegistry(self.state).get(project_id)
            task = project.create("Check the output", agent="codex")
            with TestClient(app, base_url=ORIGIN) as client:
                self.assertEqual(client.post(start, headers=key).status_code, 401)
                self.assertEqual(client.post("/api/v1/session", headers=origin, json={"password": PASSWORD}).status_code, 200)
                self.assertEqual(client.post(start, headers={"Idempotency-Key": "open-session"}).status_code, 403)
                created = client.post(start, headers=key)
                self.assertEqual(created.status_code, 201, created.text)
                sid = created.json()["session_id"]
                self.assertEqual(client.post(start, headers=key).json(), created.json())
                row = {"project_id": project_id, "task_id": None, "session_id": sid}
                store.get.return_value = row
                path = f"/api/v1/sessions/{sid}"
                send = f"{path}/messages"
                text = {"text": "Continue the analysis"}
                empty = client.get(path).json()
                self.assertTrue(empty["can_send"])
                self.assertFalse(empty["task_attached"])
                enqueue.assert_not_called()
                self.assertEqual(client.post(f"{path}/task", headers=origin, json={
                    "task_id": f"{other_id}:{task['id']}",
                }).status_code, 404)
                store.attach.assert_not_called()
                self.assertEqual(client.post(f"{path}/task", headers=origin, json={
                    "task_id": f"{project_id}:{task['id']}",
                }).status_code, 200)
                store.attach.assert_called_once_with(sid, project_id, task["id"])
                enqueue.assert_not_called()
                row["task_id"] = task["id"]
                store.turns.return_value = [{"reply": "Earlier reply", "run_id": "legacy", "state": "finished"}]
                self.assertEqual(client.get(path).json()["turns"][0]["reply"], "Earlier reply")
                store.list.return_value = [{**row, "state": "finished", "inbox_reason": "new_reply"}]
                store.inbox_counts.return_value = {
                    "pending_count": 1, "action_required_count": 0, "unread_reply_count": 1,
                }
                inbox = client.get("/api/v1/inbox").json()["sessions"]
                self.assertEqual(inbox[0]["session_id"], sid)
                self.assertEqual(inbox[0]["project_name"], "project-a")
                self.assertTrue(store.list.call_args.kwargs["attention_only"])
                self.assertEqual(client.post(f"{path}/seen", json={"run_id": "legacy"}).status_code, 403)
                self.assertEqual(client.post(f"{path}/seen", headers=origin, json={"run_id": "legacy"}).status_code, 204)
                store.mark_seen.assert_called_once_with(sid, "legacy")
                pending.return_value = True
                self.assertEqual(client.post(send, headers=key, json=text).status_code, 409)
                enqueue.assert_not_called()
                pending.return_value = False
                sent = client.post(send, headers=key, json=text)
                self.assertEqual(sent.status_code, 202, sent.text)
                enqueue.assert_called_once()
                self.assertEqual(enqueue.call_args.kwargs["task_id"], task["id"])
                self.assertEqual(enqueue.call_args.kwargs["request_scope"], f"owner:message:{sid}")
                request.return_value = {**sent.json(), "instruction": text["text"]}
                pending.return_value = True
                self.assertEqual(client.post(send, headers=key, json=text).json(), sent.json())
                self.assertEqual(client.post(send, headers=key, json={"text": "Different"}).status_code, 409)
                enqueue.assert_called_once()

                # With no selected ticket, the first message creates one reusable workspace.
                row["task_id"] = None
                request.return_value = None
                pending.return_value = False
                enqueue.reset_mock()

                def attach_workspace(session_id, project_id, task_id):
                    row["task_id"] = task_id
                    return row

                store.attach.side_effect = attach_workspace
                response = client.post(send, headers=key, json=text)
                self.assertEqual(response.status_code, 202, response.text)
                workspace_task = project.get(row["task_id"])
                self.assertEqual(workspace_task["description"], text["text"])
                self.assertIsNone(workspace_task["worktree"])
                self.assertEqual(enqueue.call_args.kwargs["task_id"], workspace_task["id"])
                request.return_value = {**response.json(), "instruction": text["text"]}
                self.assertEqual(client.post(send, headers=key, json=text).json(), response.json())
                enqueue.assert_called_once()
                store.set_lifecycle.side_effect = lambda _sid, state: row.update(lifecycle=state)
                pending.return_value = True
                self.assertEqual(client.post(f"{path}/close").status_code, 403)
                self.assertEqual(client.post(f"{path}/close", headers=origin).status_code, 409)
                self.assertEqual(client.post(f"{path}/delete", headers=origin).status_code, 409)
                store.set_lifecycle.assert_not_called()

                pending.return_value = False
                request.return_value = None
                self.assertEqual(client.post(f"{path}/close", headers=origin).status_code, 204)
                closed = client.get(path).json()
                self.assertTrue(closed["closed"])
                self.assertFalse(closed["can_send"])
                self.assertEqual(client.post(send, headers=key, json=text).status_code, 409)
                self.assertEqual(client.post(f"{path}/reopen", headers=origin).status_code, 204)
                self.assertTrue(client.get(path).json()["can_send"])
                self.assertEqual(client.post(f"{path}/delete", headers=origin).status_code, 204)
                store.set_lifecycle.assert_called_with(sid, "deleted")
                self.assertEqual(project.get(workspace_task["id"])["id"], workspace_task["id"])

                row["lifecycle"] = "open"
                store.turns.return_value = [{"reply": None, "run_id": "waiting", "state": "waiting_for_decision",
                                             "worktree_write": False}]
                with (
                    patch("agent_control.postgres_decisions.PostgresDecisionStore.open_for_run", side_effect=lambda _: {
                        "decision_id": "decision-a", "kind": "worktree_write", "agent_id": "codex",
                    }),
                    patch("agent_control.postgres_agents.PostgresAgentStore.get_agent") as agent_settings,
                ):
                    agent_settings.return_value = {"permissions": {}}
                    self.assertFalse(client.get(path).json()["decision"]["write_enabled_for_next_turn"])
                    agent_settings.return_value = {"permissions": {"worktree_write": True}}
                    refreshed = client.get(path).json()
                    self.assertTrue(refreshed["decision"]["write_enabled_for_next_turn"])
                    self.assertFalse(refreshed["turns"][-1]["worktree_write"])
                    self.assertEqual(refreshed["state"], "waiting_for_decision")

    @unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
    def test_task_event_stream_resumes_after_last_event_id(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        project_id = self.project_ids["project-a"]
        task_id = "task-0001"
        stream_path = f"/api/v1/tasks/{project_id}:{task_id}/events/stream"
        expected_scope = {"project_id": project_id, "task_id": task_id, "limit": 100}

        def read_after(cursor, **scope):
            self.assertEqual(scope, expected_scope)
            return [
                {
                    "event_id": event_id, "project_id": project_id, "task_id": task_id,
                    "type": "agent.message", "data": {"text": "line one\nline two"},
                }
                for event_id in (2, 4, 6) if event_id > cursor
            ]

        with (
            patch("agent_control.postgres_events.PostgresEventStore.read_after", side_effect=read_after) as read,
            patch("agent_control.web_events.STREAM_SECONDS", 0.05),
            patch("agent_control.web_events.POLL_SECONDS", 0.01),
        ):
            app = create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn="unused")
            with TestClient(app, base_url=ORIGIN) as client:
                self.assertEqual(client.get(stream_path).status_code, 401)
                login = client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
                self.assertEqual(login.status_code, 200)
                self.assertEqual(client.get(stream_path, headers={"Last-Event-ID": "-2"}).status_code, 400)
                self.assertEqual(client.get(stream_path, headers={"Last-Event-ID": str(2**63)}).status_code, 400)
                self.assertEqual(client.get(stream_path.replace(task_id, "task-9999")).status_code, 404)
                read.assert_not_called()

                first = client.get(stream_path, params={"after": 2})
                resumed = client.get(stream_path, params={"after": 2}, headers={"Last-Event-ID": "4"})
                self.assertEqual(first.status_code, 200)
                self.assertEqual(resumed.status_code, 200)
                self.assertTrue(resumed.headers["content-type"].startswith("text/event-stream"))
                self.assertEqual(resumed.headers["cache-control"], "no-store")
                self.assertEqual([line for line in first.text.splitlines() if line.startswith("id:")], ["id: 4", "id: 6"])
                self.assertEqual([line for line in resumed.text.splitlines() if line.startswith("id:")], ["id: 6"])
                self.assertIn('"event_cursor":"6"', resumed.text)
                self.assertIn('"text":"line one\\nline two"', resumed.text)

    @unittest.skipUnless(os.environ.get("AGC_TEST_POSTGRES_DSN"), "Requires a PostgreSQL test database")
    def test_reads_runs_and_resumes_events_within_a_project(self) -> None:
        import psycopg
        from fastapi.testclient import TestClient
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        from agent_control.postgres import PostgresStore
        from agent_control.web import create_app

        dsn = os.environ["AGC_TEST_POSTGRES_DSN"]
        schema_name = f"agc_web_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

        def drop_schema() -> None:
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

        self.addCleanup(drop_schema)
        isolated_dsn = make_conninfo(dsn, options=f"-c search_path={schema_name}")
        store = PostgresStore(isolated_dsn)
        store.migrate()
        store.register_agent("agent-a", "codex")
        project_a, project_b = (self.project_ids[name] for name in ("project-a", "project-b"))
        for project_id, run_id in ((project_a, "run-a1"), (project_b, "run-b1"), (project_a, "run-a2")):
            store.enqueue_run(
                run_id, agent_id="agent-a", project_id=project_id, task_id="task-0001",
                host_id="secret-host-id", instruction="private instruction", request_scope=project_id,
                idempotency_key=run_id,
            )

        app = create_app(self.state, origin=ORIGIN, password_hash=PASSWORD_HASH, postgres_dsn=isolated_dsn)
        client = TestClient(app, base_url=ORIGIN)
        self.addCleanup(client.close)
        events_path = f"/api/v1/projects/{project_a}/events"
        self.assertEqual(client.get(events_path).status_code, 401)
        self.assertEqual(client.get("/api/v1/runs/run-a2").status_code, 401)
        login = client.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        self.assertEqual(login.status_code, 200)

        for project_id, run_id in ((project_a, "run-a2"), (project_b, "run-b1")):
            tasks = client.get(f"/api/v1/projects/{project_id}/tasks").json()["tasks"]
            self.assertEqual([task["run_id"] for task in tasks], [run_id])
            self.assertEqual(client.get(f"/api/v1/tasks/{tasks[0]['task_id']}").json(), tasks[0])

        latest = client.get("/api/v1/runs/run-a2").json()
        self.assertTrue(latest["is_current"])
        self.assertEqual(latest["task_id"], f"{project_a}:task-0001")
        self.assertNotIn("host_id", latest)
        self.assertNotIn("instruction", latest)
        self.assertFalse(client.get("/api/v1/runs/run-a1").json()["is_current"])

        first = client.get(events_path, params={"limit": 1}).json()
        second = client.get(events_path, params={"after": first["next_event_id"]}).json()
        self.assertEqual(
            [event["run_id"] for event in first["events"] + second["events"]],
            ["run-a1", "run-a2"],
        )
        self.assertGreater(second["next_event_id"], first["next_event_id"])
        empty = client.get(events_path, params={"after": second["next_event_id"]}).json()
        self.assertEqual(empty, {"events": [], "next_event_id": second["next_event_id"]})
        self.assertEqual(client.get(events_path, params={"after": -1}).status_code, 422)
        self.assertEqual(client.get("/api/v1/projects/unknown/events").status_code, 404)

        other_task = ProjectRegistry(self.state).get(project_a).create("Another task in project A")
        store.enqueue_run(
            "run-other-task", agent_id="agent-a", project_id=project_a, task_id=other_task["id"],
            host_id="secret-host-id", instruction="another instruction", request_scope=project_a,
            idempotency_key="run-other-task",
        )
        task_events = f"/api/v1/tasks/{project_a}:task-0001/events"
        first = client.get(task_events, params={"limit": 1})
        self.assertEqual(first.status_code, 200, first.text)
        first_page = first.json()
        second = client.get(task_events, params={"after": first_page["next_event_id"]})
        self.assertEqual(second.status_code, 200, second.text)
        own_events = first_page["events"] + second.json()["events"]
        self.assertEqual([event["run_id"] for event in own_events], ["run-a1", "run-a2"])
        self.assertEqual({event["task_id"] for event in own_events}, {f"{project_a}:task-0001"})
        self.assertEqual(client.get(f"/api/v1/tasks/{project_a}:task-9999/events").status_code, 404)
