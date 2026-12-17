import os
import subprocess
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from agent_control.projects import ProjectRegistry
from agent_control.web_password import PASSWORD_FILE, PasswordHash
from agent_control.web_sessions import (
    LOGIN_ATTEMPTS,
    LOGIN_WINDOW_SECONDS,
    SESSION_COOKIE,
    SESSION_SECONDS,
    LoginThrottled,
    OwnerSessions,
)


ORIGIN = "https://agent-control.example.test"
PASSWORD = " a long test password z lewym odstępem "
PASSWORD_HASH = PasswordHash.from_password(PASSWORD)


class OwnerSessionTests(unittest.TestCase):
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
        sessions = OwnerSessions(PASSWORD_HASH)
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
        sessions = OwnerSessions(PASSWORD_HASH)
        with patch("agent_control.web_sessions.monotonic", return_value=100) as clock:
            for _ in range(LOGIN_ATTEMPTS):
                self.assertIsNone(sessions.login("wrong", None))
            with self.assertRaises(LoginThrottled):
                sessions.login(PASSWORD, None)
            clock.return_value += LOGIN_WINDOW_SECONDS
            self.assertTrue(sessions.valid(sessions.login(PASSWORD, None)))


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
