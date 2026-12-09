from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "scripts/build-kernel-update-test-repository.sh"
KERNEL_RELEASE = "6.18.64-zz-aura-ci-update"
PACKAGE_VERSION = f"{KERNEL_RELEASE}+aura1"
IMAGE_PACKAGE = f"aura-kernel-image-{KERNEL_RELEASE}"


class SignedKernelUpdateTestRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.packages = self.root / "packages"
        self.repository = self.root / "repository"
        self.packages.mkdir()
        self.gnupg = self.root / "gnupg"
        self.gnupg.mkdir(mode=0o700)

        subprocess.run(
            [
                "gpg",
                "--homedir",
                str(self.gnupg),
                "--batch",
                "--yes",
                "--pinentry-mode",
                "loopback",
                "--passphrase",
                "",
                "--quick-generate-key",
                "Aura OS Update Test <update-test@example.invalid>",
                "ed25519",
                "sign",
                "1d",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        self.fingerprint = self._fingerprint(self.gnupg)
        self.private_key = self.root / "private.asc"
        self.public_key = self.root / "public.asc"
        self.private_key.write_bytes(
            subprocess.run(
                [
                    "gpg",
                    "--homedir",
                    str(self.gnupg),
                    "--batch",
                    "--yes",
                    "--pinentry-mode",
                    "loopback",
                    "--passphrase",
                    "",
                    "--armor",
                    "--export-secret-keys",
                    self.fingerprint,
                ],
                check=True,
                capture_output=True,
                timeout=15,
            ).stdout
        )
        self.public_key.write_bytes(
            subprocess.run(
                [
                    "gpg",
                    "--homedir",
                    str(self.gnupg),
                    "--batch",
                    "--armor",
                    "--export",
                    self.fingerprint,
                ],
                check=True,
                capture_output=True,
                timeout=15,
            ).stdout
        )
        self._make_deb(
            IMAGE_PACKAGE,
            PACKAGE_VERSION,
            "amd64",
            "kmod",
            f"boot/vmlinuz-aura-{KERNEL_RELEASE}",
        )
        self._make_deb(
            "aura-kernel",
            PACKAGE_VERSION,
            "all",
            f"{IMAGE_PACKAGE} (= {PACKAGE_VERSION}), apt, gpgv, grub2-common, systemd",
            "usr/share/aura-kernel/current-version",
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    @staticmethod
    def _fingerprint(home: Path) -> str:
        output = subprocess.run(
            ["gpg", "--homedir", str(home), "--batch", "--with-colons", "--list-keys"],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout
        for line in output.splitlines():
            fields = line.split(":")
            if fields[0] == "fpr":
                return fields[9].upper()
        raise AssertionError("GPG did not report a primary-key fingerprint")

    def _make_deb(
        self,
        package: str,
        version: str,
        architecture: str,
        depends: str,
        payload_path: str,
    ) -> None:
        root = self.root / f"stage-{package}"
        (root / "DEBIAN").mkdir(parents=True)
        payload = root / payload_path
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_text("test kernel update payload\n", encoding="utf-8")
        (root / "DEBIAN/control").write_text(
            f"Package: {package}\n"
            f"Version: {version}\n"
            f"Architecture: {architecture}\n"
            "Maintainer: Aura OS test suite\n"
            f"Depends: {depends}\n"
            f"Description: Test package for {package}\n",
            encoding="utf-8",
        )
        subprocess.run(
            [
                "dpkg-deb",
                "--root-owner-group",
                "--build",
                str(root),
                str(self.packages / f"{package}.deb"),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )

    def _build(self, expected_fingerprint: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "AURA_APT_REPOSITORY_PRIVATE_KEY_FILE": str(self.private_key),
                "AURA_APT_REPOSITORY_PUBLIC_KEY_FILE": str(self.public_key),
                "AURA_APT_REPOSITORY_FINGERPRINT": expected_fingerprint or self.fingerprint,
                "AURA_APT_GNUPGHOME": str(self.gnupg),
            }
        )
        return subprocess.run(
            [
                "bash",
                str(BUILDER),
                str(self.packages),
                str(self.repository),
                "x86_64",
            ],
            cwd=ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_repository_is_signed_and_contains_the_exact_candidate_packages(self) -> None:
        result = self._build()
        self.assertEqual(result.returncode, 0, result.stderr)

        keyring = self.root / "trusted.gpg"
        subprocess.run(
            [
                "gpg",
                "--batch",
                "--yes",
                "--dearmor",
                "--output",
                str(keyring),
                str(self.public_key),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        subprocess.run(
            [
                "gpgv",
                "--keyring",
                str(keyring),
                str(self.repository / "dists/stable/InRelease"),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )

        index = (
            self.repository / "dists/stable/main/binary-amd64/Packages"
        ).read_text(encoding="utf-8")
        self.assertIn(f"Package: {IMAGE_PACKAGE}", index)
        self.assertIn(f"Version: {PACKAGE_VERSION}", index)
        self.assertIn("Architecture: amd64", index)
        self.assertIn("Package: aura-kernel\n", index)
        self.assertIn("Architecture: all", index)
        release = (self.repository / "dists/stable/Release").read_text(encoding="utf-8")
        self.assertIn("Architectures: amd64", release)
        self.assertIn("Components: main", release)
        self.assertEqual(
            (self.repository / "KERNEL-RELEASE.txt").read_text(encoding="ascii").strip(),
            KERNEL_RELEASE,
        )
        self.assertEqual(
            (self.repository / "KERNEL-PACKAGE-VERSION.txt")
            .read_text(encoding="ascii")
            .strip(),
            PACKAGE_VERSION,
        )
        self.assertTrue((self.repository / "aura-kernel-archive-key.asc").is_file())
        self.assertTrue((self.repository / "aura-kernel-archive-keyring.gpg").is_file())
        self.assertEqual(len(list((self.repository / "pool").rglob("*.deb"))), 2)

    def test_repository_builder_rejects_a_wrong_pinned_fingerprint(self) -> None:
        result = self._build("0" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fingerprint", result.stderr.lower())


if __name__ == "__main__":
    unittest.main()
