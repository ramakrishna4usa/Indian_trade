"""Local .env handling and mocked manual Kite authentication."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from indian_trade import kite
from indian_trade.market import TradeError


class KiteEnvTests(unittest.TestCase):
    def test_env_file_manual_login_and_read_only_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("# local credentials\nKITE_API_KEY=file-key\nKITE_API_SECRET='file-secret'\n", encoding="utf-8-sig")
            session = Path(tmp) / "private" / "session.json"
            with patch.object(kite, "ENV_FILE", env), patch.object(kite, "SESSION_FILE", session), patch.dict("os.environ", {}, clear=True):
                with patch.object(kite.getpass, "getpass", return_value="request-token") as prompt, patch.object(kite, "_request", return_value={"access_token":"session-token"}) as request:
                    output = io.StringIO()
                    with redirect_stdout(output):
                        kite.login()
                    prompt.assert_called_once()
                    self.assertIn("Request token", prompt.call_args.args[0])
                    form = request.call_args.kwargs["form"]
                    self.assertEqual(form["checksum"], hashlib.sha256(b"file-keyrequest-tokenfile-secret").hexdigest())
                    self.assertEqual(json.loads(session.read_text())["access_token"], "session-token")
                    self.assertNotIn("file-secret", output.getvalue())
                    self.assertNotIn("request-token", output.getvalue())
                    self.assertNotIn("session-token", output.getvalue())
                    client = kite.Kite()
                    self.assertEqual((client.key, client.token), ("file-key", "session-token"))

    def test_existing_process_environment_takes_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("KITE_API_KEY=file-key\nKITE_API_SECRET=file-secret\n")
            with patch.object(kite, "ENV_FILE", env), patch.dict("os.environ", {"KITE_API_KEY":"env-key","KITE_API_SECRET":"env-secret","KITE_ACCESS_TOKEN":"env-token"}, clear=True):
                self.assertEqual(kite.kite_credentials(), {"KITE_API_KEY":"env-key","KITE_API_SECRET":"env-secret"})
                self.assertEqual(kite.Kite().token, "env-token")

    def test_invalid_quotes_and_duplicate_do_not_disclose_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            with patch.object(kite, "ENV_FILE", env), patch.dict("os.environ", {}, clear=True):
                for content in ('KITE_API_SECRET="private-secret', "KITE_API_KEY=private-key\nKITE_API_KEY=private-key"):
                    env.write_text(content)
                    with self.assertRaises(TradeError) as error:
                        kite.kite_credentials()
                    self.assertNotIn("private-", str(error.exception))

    def test_missing_file_and_unrelated_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            with patch.object(kite, "ENV_FILE", env), patch.dict("os.environ", {}, clear=True):
                self.assertIsNone(kite.kite_credentials()["KITE_API_KEY"])
                env.write_text("UNRELATED=ignored\nKITE_API_KEY = file-key # comment\nKITE_API_SECRET=\n")
                self.assertEqual(kite.kite_credentials(), {"KITE_API_KEY":"file-key","KITE_API_SECRET":""})
                self.assertNotIn("UNRELATED", kite.kite_credentials())


if __name__ == "__main__":
    unittest.main()
