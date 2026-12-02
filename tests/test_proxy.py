import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.proxy import (
    NoProxyMatcher,
    ProxyConfigError,
    load_proxy_settings,
    mask_proxy_url,
    normalize_proxy_url,
    save_proxy_settings,
)


class NoProxyMatcherTests(unittest.TestCase):
    def test_localhost_always_bypasses(self):
        matcher = NoProxyMatcher("")
        self.assertTrue(matcher.should_bypass("http://localhost:5000/v2/"))
        self.assertTrue(matcher.should_bypass("http://127.0.0.1:8765/api/health"))
        self.assertTrue(matcher.should_bypass("http://127.9.9.9:9000/"))
        self.assertTrue(matcher.should_bypass("http://[::1]:5000/"))
        self.assertFalse(matcher.should_bypass("https://hub.docker.com/v2/"))

    def test_domains_ports_and_networks(self):
        matcher = NoProxyMatcher("hub.docker.com,.internal,example.org:8443,10.0.0.0/8")
        self.assertTrue(matcher.should_bypass("https://hub.docker.com/v2/"))
        self.assertTrue(matcher.should_bypass("https://api.hub.docker.com/v2/"))
        self.assertTrue(matcher.should_bypass("http://registry.internal/v2/"))
        self.assertTrue(matcher.should_bypass("https://example.org:8443/"))
        self.assertFalse(matcher.should_bypass("https://example.org/"))
        self.assertTrue(matcher.should_bypass("http://10.20.30.40:5000/"))
        self.assertFalse(matcher.should_bypass("http://192.168.1.5:5000/"))
        port_matcher = NoProxyMatcher("10.1.2.3:9000,[::1]:5001")
        self.assertTrue(port_matcher.should_bypass("http://10.1.2.3:9000/"))
        self.assertFalse(port_matcher.should_bypass("http://10.1.2.3:8000/"))
        self.assertTrue(port_matcher.should_bypass("http://[::1]:5001/"))
        self.assertTrue(port_matcher.should_bypass("http://[::1]:5002/"))

    def test_wildcard(self):
        matcher = NoProxyMatcher("*")
        self.assertTrue(matcher.should_bypass("https://anything.example.com/"))


class ProxyUrlTests(unittest.TestCase):
    def test_normalize(self):
        self.assertIsNone(normalize_proxy_url(""))
        self.assertEqual(
            normalize_proxy_url("127.0.0.1:7890"),
            "http://127.0.0.1:7890",
        )
        value = "socks5://user:pass@127.0.0.1:1080"
        self.assertEqual(normalize_proxy_url(value), value)

    def test_invalid(self):
        for value in ("ftp://127.0.0.1:21", "http://127.0.0.1:99999", "http://host/path"):
            with self.subTest(value=value):
                with self.assertRaises(ProxyConfigError):
                    normalize_proxy_url(value)

    def test_mask(self):
        self.assertEqual(
            mask_proxy_url("http://user:pass@127.0.0.1:7890"),
            "http://***:***@127.0.0.1:7890",
        )
        self.assertEqual(mask_proxy_url("socks5://127.0.0.1:1080"), "socks5://127.0.0.1:1080")


class SettingsFileTests(unittest.TestCase):
    def test_file_overrides_environment_and_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(
                os.environ,
                {
                    "IMAGE_PIER_PROXY": "",
                    "HTTPS_PROXY": "http://env.proxy:7890",
                    "HTTP_PROXY": "",
                    "ALL_PROXY": "",
                    "IMAGE_PIER_NO_PROXY": "",
                    "NO_PROXY": "env.local",
                },
                clear=False,
            ):
                settings = load_proxy_settings(root)
                self.assertEqual(settings.proxy_url, "http://env.proxy:7890")
                self.assertEqual(settings.source, "env")

                save_proxy_settings(root, "socks5://127.0.0.1:1080", "localhost,.internal")
                settings = load_proxy_settings(root)
                self.assertEqual(settings.source, "file")
                self.assertEqual(settings.proxy_url, "socks5://127.0.0.1:1080")
                self.assertEqual(settings.no_proxy, "localhost,.internal")
                mode = os.stat(root / "settings.json").st_mode & 0o777
                self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
