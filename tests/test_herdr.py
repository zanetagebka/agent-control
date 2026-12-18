import unittest
from unittest.mock import Mock, call, patch

from agent_control.herdr import run_in_herdr


class HerdrTests(unittest.TestCase):
    def setUp(self) -> None:
        self.command = ["/runner", "/worktree", "--", "codex", "exec", "Read the README"]
        self.terminal = {
            "address": "t13", "created_ms": 100, "argv": self.command, "cwd": "/worktree",
            "labels": {"agc_run": "run-one"}, "state": "live",
        }
        self.record = Mock()

    def run_terminal(self):
        return run_in_herdr("/herdr-core", "run-one", "/worktree", self.command, self.record)

    @patch("agent_control.herdr.sleep")
    @patch("agent_control.herdr._request")
    def test_tracks_the_same_terminal_from_launch_to_exit(self, request, _sleep):
        request.side_effect = [
            {"address": "t13", "state": "live"},
            self.terminal,
            {**self.terminal, "state": "finished", "reason": "exited", "exit_code": 0},
        ]
        self.assertEqual(self.run_terminal(), 0)
        self.record.assert_called_once_with("t13", 100)
        self.assertEqual(request.call_args_list, [
            call("/herdr-core", "run", "--json", "--bg", "--no-parent",
                 "--cwd", "/worktree", "--label", "agc_run=run-one", "--", *self.command),
            call("/herdr-core", "get", "--json", "t13"),
            call("/herdr-core", "get", "--json", "t13"),
        ])

    @patch("agent_control.herdr.sleep")
    @patch("agent_control.herdr._request")
    def test_rejects_replaced_or_lost_program(self, request, _sleep):
        for change in (
            {"created_ms": 200}, {"argv": ["/bin/sh"]}, {"labels": {"agc_run": "other"}},
            {"reason": "lost"},
        ):
            with self.subTest(change=change):
                request.side_effect = [{"address": "t13"}, self.terminal, {**self.terminal, **change}]
                with self.assertRaises(RuntimeError):
                    self.run_terminal()

    @patch("agent_control.herdr._request")
    def test_records_a_program_that_finishes_before_the_first_get(self, request):
        request.side_effect = [
            {"address": "t13", "state": "finished", "exit_code": 0},
            {**self.terminal, "state": "finished", "reason": "exited", "exit_code": 0},
        ]
        self.assertEqual(self.run_terminal(), 0)
        self.record.assert_called_once_with("t13", 100)

    @patch("agent_control.herdr._request")
    def test_rejects_remote_address_before_binding(self, request):
        request.return_value = {**self.terminal, "address": "other/t13"}
        with self.assertRaises(RuntimeError):
            self.run_terminal()
        self.record.assert_not_called()
