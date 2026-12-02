import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from app.accelerator import (
    AcceleratedRegistryClient,
    AcceleratorConfigError,
    load_accelerator_settings,
    mirror_endpoint_for,
    normalize_mirror_url,
    save_accelerator_settings,
)
from app.registry import Endpoint, RegistryError


class AcceleratorSettingsTests(unittest.TestCase):
    def test_save_and_load_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = save_accelerator_settings(
                root,
                True,
                [
                    {"registry": "docker.io", "mirror": "docker.m.daocloud.io"},
                    {"registry": "ghcr.io", "mirror": "https://ghcr.nju.edu.cn/"},
                ],
            )
            self.assertTrue(settings.enabled)
            self.assertEqual(settings.rules[0].registry, "docker.io")
            self.assertEqual(settings.rules[0].mirror, "https://docker.m.daocloud.io")
            self.assertEqual(settings.rules[1].mirror, "https://ghcr.nju.edu.cn")
            self.assertEqual((root / "accelerator.json").stat().st_mode & 0o777, 0o600)

            loaded = load_accelerator_settings(root)
            self.assertTrue(loaded.enabled)
            self.assertEqual(len(loaded.rules), 2)
            self.assertIsNone(loaded.error)

    def test_disabled_settings_do_not_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save_accelerator_settings(
                root,
                False,
                [{"registry": "docker.io", "mirror": "https://docker.m.daocloud.io"}],
            )
            loaded = load_accelerator_settings(root)
            origin = Endpoint("docker.io", "https://registry-1.docker.io", "dockerhub", "Docker Hub")
            self.assertIsNone(mirror_endpoint_for(origin, loaded))

    def test_mirror_endpoint_uses_origin_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save_accelerator_settings(
                root,
                True,
                [{"registry": "index.docker.io", "mirror": "https://docker.m.daocloud.io"}],
            )
            loaded = load_accelerator_settings(root)
            origin = Endpoint("docker.io", "https://registry-1.docker.io", "dockerhub", "Docker Hub")
            mirror = mirror_endpoint_for(origin, loaded)
            self.assertIsNotNone(mirror)
            self.assertEqual(mirror.host, "docker.io")
            self.assertEqual(mirror.registry_url, "https://docker.m.daocloud.io")
            self.assertEqual(mirror.label, "docker.m.daocloud.io")

    def test_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(AcceleratorConfigError):
                save_accelerator_settings(root, True, [{"registry": "", "mirror": "https://x.test"}])
            with self.assertRaises(AcceleratorConfigError):
                save_accelerator_settings(root, True, [{"registry": "docker.io", "mirror": "ftp://x.test"}])
            with self.assertRaises(AcceleratorConfigError):
                save_accelerator_settings(
                    root,
                    True,
                    [
                        {"registry": "docker.io", "mirror": "https://a.test"},
                        {"registry": "index.docker.io", "mirror": "https://b.test"},
                    ],
                )
            with self.assertRaises(AcceleratorConfigError):
                save_accelerator_settings(
                    root, True, [{"registry": "docker.io", "mirror": "http://user:pass@a.test"}]
                )

    def test_corrupt_file_is_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "accelerator.json").write_text("{not json", encoding="utf-8")
            loaded = load_accelerator_settings(root)
            self.assertFalse(loaded.enabled)
            self.assertIsNotNone(loaded.error)
            self.assertEqual(loaded.rules, [])

    def test_normalize_mirror(self):
        self.assertEqual(normalize_mirror_url("docker.m.daocloud.io"), "https://docker.m.daocloud.io")
        self.assertEqual(normalize_mirror_url("http://127.0.0.1:5000/"), "http://127.0.0.1:5000")
        with self.assertRaises(AcceleratorConfigError):
            normalize_mirror_url("https://mirror.test/v2")


class _FakeClient:
    def __init__(self, name, fail_resolve=False, fail_blob=False):
        self.name = name
        self.fail_resolve = fail_resolve
        self.fail_blob = fail_blob

    async def resolve(self, reference, platform="linux/amd64"):
        if self.fail_resolve:
            raise RegistryError(f"{self.name} resolve failed", 502)
        return {"source": self.name}

    @asynccontextmanager
    async def open_blob(self, digest):
        if self.fail_blob:
            raise RegistryError(f"{self.name} blob failed", 502)
        yield self.name

    @asynccontextmanager
    async def open_external(self, url):
        yield self.name


class AcceleratedClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_uses_mirror_first(self):
        mirror = _FakeClient("mirror")
        origin = _FakeClient("origin")
        client = AcceleratedRegistryClient([mirror, origin])
        plan = await client.resolve("latest")
        self.assertEqual(plan["source"], "mirror")
        self.assertTrue(client.used_mirror)
        self.assertFalse(client.fallback_used)
        self.assertEqual(client.active_index, 0)

    async def test_resolve_falls_back_to_origin(self):
        mirror = _FakeClient("mirror", fail_resolve=True)
        origin = _FakeClient("origin")
        client = AcceleratedRegistryClient([mirror, origin])
        plan = await client.resolve("latest")
        self.assertEqual(plan["source"], "origin")
        self.assertFalse(client.used_mirror)
        self.assertTrue(client.fallback_used)
        self.assertEqual(client.active_index, 1)

    async def test_resolve_all_failed_raises_origin_error(self):
        client = AcceleratedRegistryClient(
            [_FakeClient("mirror", fail_resolve=True), _FakeClient("origin", fail_resolve=True)]
        )
        with self.assertRaises(RegistryError) as caught:
            await client.resolve("latest")
        self.assertIn("origin resolve failed", str(caught.exception))

    async def test_blob_falls_back_after_mirror_failure(self):
        mirror = _FakeClient("mirror", fail_blob=True)
        origin = _FakeClient("origin")
        client = AcceleratedRegistryClient([mirror, origin])
        async with client.open_blob("sha256:abc") as value:
            self.assertEqual(value, "origin")
        self.assertTrue(client.fallback_used)
        self.assertFalse(client.used_mirror)


if __name__ == "__main__":
    unittest.main()
