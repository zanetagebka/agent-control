import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from agent_control.web_launcher import BACKEND_TARGET, _panel_is_served
from agent_control.web_postgres import local_postgres


HOST = "mac.example.ts.net"


class TailscaleRouteTests(unittest.TestCase):
    def setUp(self):
        self.panel = {
            "TCP": {"443": {"HTTPS": True}},
            "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": BACKEND_TARGET}}}},
        }

    def test_detects_private_panel_route(self):
        self.assertFalse(_panel_is_served({}, HOST, 443))
        self.assertTrue(_panel_is_served(self.panel, HOST, 443))
        self.assertTrue(_panel_is_served({"Foreground": {"session": self.panel}}, HOST, 443))

    def test_rejects_preview_on_another_port_of_same_hostname(self):
        self.panel["Web"][f"{HOST}:8443"] = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:4173"}}}
        with self.assertRaisesRegex(RuntimeError, "another app or preview"):
            _panel_is_served(self.panel, HOST, 443)

    def test_rejects_funnel_even_when_the_proxy_points_to_the_panel(self):
        self.panel["AllowFunnel"] = {f"{HOST}:443": True}
        with self.assertRaisesRegex(RuntimeError, "Funnel enabled"):
            _panel_is_served({"Foreground": {"session": self.panel}}, HOST, 443)


class LocalPostgresTests(unittest.TestCase):
    @patch("agent_control.web_postgres._postgres_bin", return_value=Path("/postgres/bin"))
    @patch("agent_control.web_postgres.subprocess.run")
    def test_stops_owned_cluster_when_the_api_fails(self, run, _bin):
        run.side_effect = [
            subprocess.CompletedProcess([], code) for code in (0, 3, 0, 0, 0)
        ]
        with TemporaryDirectory() as state:
            with self.assertRaisesRegex(RuntimeError, "API failed"):
                with local_postgres(Path(state)) as dsn:
                    socket_dir = Path(parse_qs(urlsplit(dsn).query)["host"][0])
                    self.assertEqual(socket_dir.stat().st_mode & 0o777, 0o700)
                    raise RuntimeError("API failed")

        self.assertFalse(socket_dir.exists())
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], [
            "--no-locale", "status", "start", "status", "stop",
        ])
        self.assertIn(f"-c listen_addresses= -k {socket_dir}", run.call_args_list[2].args[0][-2])

    @patch("agent_control.web_postgres._postgres_bin", return_value=Path("/postgres/bin"))
    @patch("agent_control.web_postgres.subprocess.run", return_value=subprocess.CompletedProcess([], 0))
    def test_leaves_running_cluster_alone(self, run, _bin):
        with TemporaryDirectory() as state:
            data = Path(state) / "web-postgres"
            data.mkdir()
            (data / "PG_VERSION").touch()
            with self.assertRaisesRegex(RuntimeError, "Expected a stopped PostgreSQL cluster"):
                with local_postgres(Path(state)):
                    self.fail("An existing cluster must be left alone")
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["status"])
