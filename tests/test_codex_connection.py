import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_control.codex_credentials import AUTH_FILE, CodexCredentials


def write_auth(home: Path, refresh: str, account: str = "test-account"):
    path = home / AUTH_FILE
    path.write_text(json.dumps({
        "auth_mode": "chatgpt",
        "tokens": {"access_token": "fixture-access", "refresh_token": refresh, "account_id": account},
    }))
    path.chmod(0o600)


class CodexCredentialsTests(unittest.TestCase):
    def test_isolated_homes_reuse_the_latest_credentials(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sign-in"
            source.mkdir()
            write_auth(source, "first-refresh")
            credentials = CodexCredentials(root, "project-one")
            other_project = CodexCredentials(root, "project-two")
            with credentials.lease():
                credentials.save_sign_in(source)
                self.assertFalse(other_project.has_sign_in())
                with self.assertRaises(BlockingIOError), credentials.lease():
                    self.fail("A reconnect must wait for the worker.")
                with credentials.run_home() as first_home:
                    self.assertTrue((first_home / "sessions").is_dir())
                    write_auth(first_home, "rotated-refresh")
                with credentials.run_home() as second_home:
                    self.assertNotEqual(first_home, second_home)
                    self.assertFalse(first_home.exists())
                    self.assertIn("rotated-refresh", (second_home / AUTH_FILE).read_text())

    def test_a_run_cannot_replace_the_saved_account(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sign-in"
            source.mkdir()
            write_auth(source, "original")
            credentials = CodexCredentials(root, "project-one")
            with credentials.lease():
                credentials.save_sign_in(source)
                with self.assertRaisesRegex(RuntimeError, "changed account"):
                    with credentials.run_home() as home:
                        write_auth(home, "other-refresh", account="different-account")
                self.assertIn("original", (credentials.root / AUTH_FILE).read_text())


@unittest.skipUnless(find_spec("fastapi") and find_spec("pydantic"), "Requires the optional web dependencies")
class CodexDeviceLoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_owner_session_receives_the_challenge(self):
        from agent_control.web_codex_login import CodexDeviceLogin

        with TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "codex-fixture"
            approved = root / "approve"
            fake.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, pathlib, sys, time\n"
                "for line in sys.stdin:\n"
                "    message = json.loads(line)\n"
                "    if message.get('method') == 'initialize':\n"
                "        assert message['params']['capabilities']['experimentalApi']\n"
                "        print(json.dumps({'id': 1, 'result': {}}), flush=True)\n"
                "    if message.get('method') == 'account/login/start':\n"
                "        assert message['params']['type'] == 'chatgptDeviceCode'\n"
                "        print(json.dumps({'id': 2, 'result': {'type': 'chatgptDeviceCode', 'loginId': 'login-one',"
                " 'verificationUrl': 'https://auth.openai.com/codex/device', 'userCode': 'TEST-1234'}}), flush=True)\n"
                f"        while not pathlib.Path({str(approved)!r}).exists():\n"
                "            time.sleep(0.01)\n"
                "        path = pathlib.Path(os.environ['CODEX_HOME']) / 'auth.json'\n"
                "        path.write_text(json.dumps({'auth_mode': 'chatgpt', 'tokens': "
                "{'access_token': 'fixture-access', 'refresh_token': 'fixture-refresh', 'account_id': 'fixture'}}))\n"
                "        path.chmod(0o600)\n"
                "        print(json.dumps({'method': 'account/login/completed', 'params': "
                "{'loginId': 'login-one', 'success': True}}), flush=True)\n"
                "        break\n"
            )
            fake.chmod(0o700)
            login = CodexDeviceLogin(CodexCredentials(root, "project-one"), str(fake))
            try:
                challenge = await login.start("owner-one")
                self.assertEqual(challenge["challenge"]["code"], "TEST-1234")
                self.assertIsNone((await login.status("other-session"))["challenge"])
                with self.assertRaises(RuntimeError):
                    await login.start("other-session")
                approved.touch()
                for _ in range(50):
                    status = await login.status("owner-one")
                    if status["status"] != "connecting":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(status["status"], "connected")
                self.assertNotIn("fixture-access", str(status))
            finally:
                await login.cancel()
