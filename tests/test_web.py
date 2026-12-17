import subprocess
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_control.projects import ProjectRegistry
from agent_control.web_sessions import OwnerSessions, SESSION_COOKIE, SESSION_SECONDS


ORIGIN = "https://agent-control.example.test"
ACCESS_CODE = "a" * 64


class OwnerSessionTests(unittest.TestCase):
    def test_session_rotation_expiry_and_logout(self) -> None:
        sessions = OwnerSessions(ACCESS_CODE)
        with patch("agent_control.web_sessions.monotonic", return_value=100) as clock:
            self.assertIsNone(sessions.login("wrong", None))
            first = sessions.login(ACCESS_CODE, None)
            self.assertTrue(sessions.valid(first))
            second = sessions.login(ACCESS_CODE, first)
            self.assertFalse(sessions.valid(first))
            self.assertTrue(sessions.valid(second))
            sessions.logout(second)
            self.assertFalse(sessions.valid(second))
            expiring = sessions.login(ACCESS_CODE, None)
            clock.return_value += SESSION_SECONDS
            self.assertFalse(sessions.valid(expiring))


@unittest.skipUnless(find_spec("fastapi") and find_spec("httpx"), "Requires the optional web-test dependencies")
class WebReadApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient

        from agent_control.web import create_app

        directory = TemporaryDirectory(prefix="agc-web-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        state = root / "state"
        registry = ProjectRegistry(state)
        for name in ("project-a", "project-b"):
            repository = root / name
            subprocess.run(["git", "init", "-q", "-b", "main", str(repository)], check=True)
            controller = registry.attach(repository)
            task = controller.create(f"Task for {name}")
            self.assertEqual(task["id"], "task-0001")

        client = TestClient(create_app(state, origin=ORIGIN, access_code=ACCESS_CODE), base_url=ORIGIN)
        self.addCleanup(client.close)
        self.client = client

    def test_signin_reads_projects_and_tasks_without_disclosing_host_paths(self) -> None:
        unauthorized = self.client.get("/api/v1/projects")
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unauthorized.json()["error"]["code"], "session_required")
        self.assertEqual(unauthorized.headers["Cache-Control"], "no-store")

        login = self.client.post("/api/v1/session", json={"access_code": ACCESS_CODE}, headers={"Origin": ORIGIN})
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
        body = {"access_code": ACCESS_CODE}
        self.assertEqual(self.client.post(path, json=body).status_code, 403)
        self.assertEqual(self.client.post(path, json=body, headers={"Origin": "https://other.example.test"}).status_code, 403)
        headers = {"Origin": ORIGIN}
        self.assertEqual(self.client.post(path, json={"access_code": "wrong"}, headers=headers).status_code, 401)
        self.assertEqual(self.client.post(path, json=body, headers=headers).status_code, 200)
        self.assertEqual(self.client.delete(path).status_code, 403)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 401)
