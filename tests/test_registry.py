import unittest

from app.registry import PlatformNotFound, _choose_manifest, _sort_tags, parse_reference


class ParseReferenceTests(unittest.TestCase):
    def test_docker_hub_official_and_tag(self):
        parsed = parse_reference("nginx:1.27", "docker.io")
        self.assertEqual(parsed.endpoint.host, "docker.io")
        self.assertEqual(parsed.repo, "library/nginx")
        self.assertEqual(parsed.tag, "1.27")
        self.assertEqual(parsed.reference, "1.27")
        self.assertFalse(parsed.explicit_registry)

    def test_full_registry_reference(self):
        parsed = parse_reference("https://ghcr.io/Acme/App:latest", "docker.io")
        self.assertTrue(parsed.explicit_registry)
        self.assertEqual(parsed.endpoint.host, "ghcr.io")
        self.assertEqual(parsed.repo, "Acme/App")
        self.assertEqual(parsed.tag, "latest")
        self.assertEqual(parsed.display_repo, "ghcr.io/Acme/App")

    def test_local_registry_port(self):
        parsed = parse_reference("localhost:5000/team/app:dev", "docker.io")
        self.assertTrue(parsed.explicit_registry)
        self.assertEqual(parsed.endpoint.host, "localhost:5000")
        self.assertEqual(parsed.repo, "team/app")
        self.assertEqual(parsed.tag, "dev")

    def test_docker_alias(self):
        parsed = parse_reference("docker.io/library/nginx", "ghcr.io")
        self.assertEqual(parsed.endpoint.host, "docker.io")
        self.assertEqual(parsed.repo, "library/nginx")
        self.assertIsNone(parsed.reference)

    def test_digest_reference(self):
        digest = "sha256:" + "a" * 64
        parsed = parse_reference(f"alpine@{digest}", "docker.io")
        self.assertEqual(parsed.digest, digest)
        self.assertEqual(parsed.reference, digest)
        self.assertIsNone(parsed.tag)

    def test_keyword_has_no_reference(self):
        parsed = parse_reference("alpine", "docker.io")
        self.assertEqual(parsed.repo, "library/alpine")
        self.assertIsNone(parsed.reference)

    def test_invalid_values(self):
        for value in ("", "bad repo", "nginx:bad tag", "ghcr.io/owner/repo@sha256:xyz"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_reference(value, "docker.io")


class PlatformChoiceTests(unittest.TestCase):
    def setUp(self):
        self.entries = [
            {"digest": "sha256:" + "a" * 64, "platform": {"os": "linux", "architecture": "amd64"}},
            {
                "digest": "sha256:" + "b" * 64,
                "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"},
            },
            {
                "digest": "sha256:" + "c" * 64,
                "platform": {"os": "unknown", "architecture": "unknown"},
            },
        ]

    def test_arm64_prefers_v8(self):
        chosen = _choose_manifest(self.entries, "linux/arm64")
        self.assertEqual(chosen["digest"], "sha256:" + "b" * 64)

    def test_exact_variant(self):
        chosen = _choose_manifest(self.entries, "linux/arm64/v8")
        self.assertEqual(chosen["digest"], "sha256:" + "b" * 64)

    def test_missing_platform_lists_available(self):
        with self.assertRaises(PlatformNotFound) as caught:
            _choose_manifest(self.entries, "windows/amd64")
        self.assertIn("linux/amd64", caught.exception.available)
        self.assertIn("linux/arm64/v8", caught.exception.available)


class TagSortTests(unittest.TestCase):
    def test_common_tags_precede_noise(self):
        ordered = _sort_tags(
            [
                "debug-0123456789abcdef",
                "latest",
                "1.2.3",
                "update-available-0123456789abcdef",
                "nonroot",
                "v2.0.0",
            ]
        )
        self.assertEqual(ordered[0], "latest")
        self.assertEqual(set(ordered[1:3]), {"1.2.3", "v2.0.0"})
        self.assertLess(ordered.index("nonroot"), ordered.index("debug-0123456789abcdef"))
        self.assertLess(
            ordered.index("nonroot"),
            ordered.index("update-available-0123456789abcdef"),
        )


if __name__ == "__main__":
    unittest.main()
