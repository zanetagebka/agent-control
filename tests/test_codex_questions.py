"""Exercise the phone decision protocol with a local stand-in for Codex."""

import sys
import textwrap
import unittest
from importlib.util import find_spec
from unittest.mock import Mock, patch


_APP_SERVER = textwrap.dedent("""\
    import json
    import signal
    import sys

    # Fail promptly if the test protocol stalls while waiting for input.
    signal.alarm(10)

    def receive():
        return json.loads(sys.stdin.readline())

    def send(message):
        print(json.dumps(message), flush=True)

    send({"id": receive()["id"], "result": {}})
    assert receive()["method"] == "initialized"
    thread = receive()
    params = thread["params"]
    assert params["approvalPolicy"] == "never"
    tools = [tool["name"] for tool in params["dynamicTools"]]
    writable = params["sandbox"] == "workspace-write"
    assert tools == (["agc_choose"] if writable else ["agc_choose", "agc_request_worktree_write"])
    send({"id": thread["id"], "result": {"thread": {"id": "thread"}}})
    turn = receive()
    assert turn["params"]["threadId"] == "thread"
    send({"id": turn["id"], "result": {"turn": {"id": "turn"}}})

    if not writable:
        send({"id": "tool-request", "method": "item/tool/call", "params": {
            "threadId": "thread", "turnId": "turn", "tool": "agc_request_worktree_write",
            "arguments": {"reason": "Update README."}
        }})
        response = receive()
        assert response["id"] == "tool-request"
        assert response["result"]["contentItems"][0]["text"] == (
            "Write access was declined. Continue only with read-only work."
        )

    send({"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn",
          "item": {"type": "agentMessage", "text": "Writable turn." if writable else "Read-only turn."}}})
    send({"method": "turn/completed", "params": {"threadId": "thread",
          "turn": {"id": "turn", "status": "completed"}}})
""")


@unittest.skipUnless(find_spec("psycopg"), "Requires the optional PostgreSQL driver")
class CodexQuestionTests(unittest.TestCase):
    def test_write_request_can_be_declined_or_end_the_read_only_turn(self):
        from agent_control.codex_questions import run_with_questions

        command = [sys.executable, "-u", "-c", _APP_SERVER]
        for choice, expected_reply in (
            ("decline", "Read-only turn."),
            ("end_turn", "This turn ended without granting write access."),
        ):
            with self.subTest(choice=choice), patch("agent_control.codex_questions.PostgresDecisionStore") as store_type:
                decisions = store_type.return_value
                decisions.selected_option.return_value = choice
                store = Mock()
                result, reply = run_with_questions(command, "Update README.", "read-only", store, "run-a", "worker-a")
                self.assertEqual(result, 0)
                self.assertTrue(reply.startswith(expected_reply), reply)
                decisions.open_question.assert_called_once()
                self.assertEqual(decisions.open_question.call_args.kwargs["kind"], "worktree_write")
                self.assertEqual(decisions.open_question.call_args.kwargs["run_id"], "run-a")
                store.set_claimed_run_state.assert_called_once_with("run-a", "worker-a", "active")
                store.update_permissions.assert_not_called()

    def test_new_writable_turn_does_not_expose_the_write_request_tool(self):
        from agent_control.codex_questions import run_with_questions

        with patch("agent_control.codex_questions.PostgresDecisionStore") as store_type:
            result = run_with_questions(
                [sys.executable, "-u", "-c", _APP_SERVER],
                "Continue with the update.", "workspace-write", Mock(), "run-b", "worker-a",
            )
            self.assertEqual(result, (0, "Writable turn."))
            store_type.return_value.open_question.assert_not_called()
