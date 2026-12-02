import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.auth import AuthConfigError, AuthManager, LoginRateLimiter

AUTH_ENV = {
    "IMAGE_PIER_USERNAME": "",
    "IMAGE_PIER_PASSWORD": "",
    "IMAGE_PIER_SESSION_SECRET": "",
    "IMAGE_PIER_SESSION_TTL": "",
    "IMAGE_PIER_COOKIE_SECURE": "",
}


class AuthManagerTests(unittest.TestCase):
    def test_fresh_instance_requires_setup(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AUTH_ENV):
            manager = AuthManager(Path(directory))
            self.assertTrue(manager.setup_required)
            self.assertIsNone(manager.username)
            self.assertFalse(manager.verify_credentials("admin", "password123"))
            self.assertIsNone(manager.verify_session(None))
            self.assertTrue((Path(directory) / "session-secret").exists())

    def test_setup_login_and_session(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AUTH_ENV):
            root = Path(directory)
            manager = AuthManager(root)
            token = manager.setup("admin", "password123")

            self.assertFalse(manager.setup_required)
            self.assertEqual(manager.username, "admin")
            self.assertTrue(manager.verify_credentials("admin", "password123"))
            self.assertFalse(manager.verify_credentials("admin", "wrong-password"))
            self.assertFalse(manager.verify_credentials("guest", "password123"))
            self.assertEqual(manager.verify_session(token), "admin")
            self.assertIsNone(manager.verify_session(token + "x"))
            self.assertIsNone(manager.verify_session("not-a-token"))

            auth_file = root / "auth.json"
            self.assertTrue(auth_file.exists())
            self.assertEqual(auth_file.stat().st_mode & 0o777, 0o600)
            content = auth_file.read_text(encoding="utf-8")
            self.assertNotIn("password123", content)
            self.assertEqual(json.loads(content)["username"], "admin")
            self.assertEqual((root / "session-secret").stat().st_mode & 0o777, 0o600)

            with self.assertRaises(AuthConfigError):
                manager.setup("other", "password456")

    def test_reload_keeps_credentials_and_session(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AUTH_ENV):
            root = Path(directory)
            first = AuthManager(root)
            token = first.setup("admin", "password123")

            second = AuthManager(root)
            self.assertFalse(second.setup_required)
            self.assertTrue(second.verify_credentials("admin", "password123"))
            self.assertEqual(second.verify_session(token), "admin")

    def test_expired_session_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AUTH_ENV):
            manager = AuthManager(Path(directory))
            manager.setup("admin", "password123")
            manager.session_ttl = -1
            token = manager.create_session("admin")
            self.assertIsNone(manager.verify_session(token))

    def test_environment_credentials_override_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {
                **AUTH_ENV,
                "IMAGE_PIER_USERNAME": "boss",
                "IMAGE_PIER_PASSWORD": "supersecret",
            }
            with patch.dict(os.environ, env):
                manager = AuthManager(Path(directory))
                self.assertFalse(manager.setup_required)
                self.assertEqual(manager.source, "env")
                self.assertTrue(manager.verify_credentials("boss", "supersecret"))
                self.assertFalse(manager.verify_credentials("admin", "supersecret"))
                token = manager.create_session("boss")
                self.assertEqual(manager.verify_session(token), "boss")
                with self.assertRaises(AuthConfigError):
                    manager.setup("x", "password123")

    def test_short_environment_password_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {**AUTH_ENV, "IMAGE_PIER_PASSWORD": "short"}
            with patch.dict(os.environ, env):
                manager = AuthManager(Path(directory))
                self.assertIsNotNone(manager.error)
                self.assertFalse(manager.setup_required)

    def test_corrupt_auth_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AUTH_ENV):
            root = Path(directory)
            (root / "auth.json").write_text("{not json", encoding="utf-8")
            manager = AuthManager(root)
            self.assertIsNotNone(manager.error)
            self.assertFalse(manager.setup_required)
            self.assertFalse(manager.verify_credentials("admin", "password123"))
            with self.assertRaises(AuthConfigError):
                manager.create_session("admin")


class RateLimiterTests(unittest.TestCase):
    def test_blocks_after_failures_and_resets(self):
        limiter = LoginRateLimiter(max_failures=2, window=60)
        self.assertEqual(limiter.retry_after("127.0.0.1"), 0)
        limiter.record_failure("127.0.0.1")
        self.assertEqual(limiter.retry_after("127.0.0.1"), 0)
        limiter.record_failure("127.0.0.1")
        self.assertGreater(limiter.retry_after("127.0.0.1"), 0)
        self.assertEqual(limiter.retry_after("10.0.0.1"), 0)
        limiter.reset("127.0.0.1")
        self.assertEqual(limiter.retry_after("127.0.0.1"), 0)


if __name__ == "__main__":
    unittest.main()
