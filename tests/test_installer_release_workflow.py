from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class InstallerReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = (ROOT / ".github/workflows/installer-iso.yml").read_text(
            encoding="utf-8"
        )

    def test_release_is_tag_gated_and_waits_for_all_release_prerequisites(self) -> None:
        self.assertIn("  create-draft-installation-release:", self.workflow)
        job = self.workflow.split("  create-draft-installation-release:", 1)[1].split(
            "  publish-kernel-apt-repository:", 1
        )[0]
        self.assertIn("if: startsWith(github.ref, 'refs/tags/v')", job)
        self.assertIn("      - install-and-boot", job)
        self.assertIn("      - publish-kernel-apt-repository", job)
        self.assertIn("contents: write", job)

    def test_release_reverifies_every_architecture_and_signature_sidecar(self) -> None:
        job = self.workflow.split("  create-draft-installation-release:", 1)[1].split(
            "  publish-kernel-apt-repository:", 1
        )[0]
        for architecture in ("x86_64", "aarch64", "riscv64"):
            self.assertIn(architecture, job)
        for suffix in (
            ".sha256",
            ".sha256.sig",
            ".pub",
            ".pub.fingerprint",
            ".provenance.json",
            ".eltorito.txt",
        ):
            self.assertIn(suffix, job)
        self.assertIn("openssl pkeyutl -verify", job)
        self.assertIn("sha256sum --check", job)
        self.assertIn("expected_fingerprint", job)
        self.assertIn("actual_fingerprint", job)

    def test_release_workflow_is_triggered_by_push_and_pull_request_changes(self) -> None:
        self.assertEqual(
            self.workflow.count('tests/test_installer_release_workflow.py'),
            2,
        )

    def test_automatic_release_stays_draft_and_discloses_support_boundary(self) -> None:
        job = self.workflow.split("  create-draft-installation-release:", 1)[1].split(
            "  publish-kernel-apt-repository:", 1
        )[0]
        self.assertIn("gh release create", job)
        self.assertIn('--repo "$GITHUB_REPOSITORY"', job)
        self.assertIn("--draft", job)
        self.assertIn("RISC-V Secure Boot chain is not yet supported", job)
        self.assertIn("physical-device validation", job)
        self.assertNotIn("--latest", job)


if __name__ == "__main__":
    unittest.main()
