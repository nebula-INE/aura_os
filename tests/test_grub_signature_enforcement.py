from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREPARE = ROOT / "scripts/prepare-grub-signing-key.sh"
BUILDER = ROOT / "scripts/build-signed-grub-efi.sh"
UPDATE_GRUB_MENU = ROOT / "system/base/kernel/update-grub-menu"
MODULES = (
    "part_gpt", "ext2", "search", "search_label", "search_fs_uuid",
    "probe", "normal", "linux", "gzio", "pgp", "gcry_rsa",
    "gcry_sha1", "gcry_sha256",
    "configfile", "echo", "test", "regexp", "halt", "reboot",
)


class GrubSignatureEnforcementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.key_dir = self.root / "grub-key"
        self.github_env = self.root / "github-env"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.rootfs = self.root / "rootfs"
        self.module_dir = self.rootfs / "usr/lib/grub/x86_64-efi"
        self.module_dir.mkdir(parents=True)
        for module in MODULES:
            (self.module_dir / f"{module}.mod").write_bytes(f"module:{module}".encode())

        self.uefi_key = self.root / "uefi-private.pem"
        self.uefi_cert = self.root / "uefi-certificate.pem"
        subprocess.run(
            [
                "openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                "-nodes", "-sha256", "-days", "30",
                "-keyout", str(self.uefi_key), "-out", str(self.uefi_cert),
                "-subj", "/CN=Aura GRUB test signing/",
            ],
            check=True, capture_output=True, timeout=30,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_prepare(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(extra)
        env["GITHUB_ENV"] = str(self.github_env)
        return subprocess.run(
            ["bash", str(PREPARE), str(self.key_dir)],
            cwd=ROOT, env=env, check=False, capture_output=True,
            text=True, timeout=90,
        )

    def prepare_key(self) -> tuple[str, Path, Path]:
        result = self.run_prepare(GITHUB_REF="refs/pull/29/merge", GITHUB_RUN_ID="12345")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        env_text = self.github_env.read_text(encoding="utf-8")
        values = dict(line.split("=", 1) for line in env_text.splitlines() if "=" in line)
        self.assertEqual(values["AURA_GRUB_SIGNING_MODE"], "ci-ephemeral")
        fingerprint = values["AURA_GRUB_SIGNING_KEY_ID"]
        public_key = Path(values["AURA_GRUB_PUBLIC_KEY_FILE"])
        gnupg_home = Path(values["AURA_GRUB_SIGNING_GNUPGHOME"])
        self.assertEqual((self.key_dir / "private.asc").stat().st_mode & 0o777, 0o600)
        self.assertTrue(public_key.is_file())
        self.assertGreater(public_key.stat().st_size, 0)
        self.assertNotIn("BEGIN PGP PRIVATE KEY BLOCK", public_key.read_text(errors="ignore"))
        return fingerprint, public_key, gnupg_home

    def test_pull_request_key_is_ephemeral_and_exports_only_public_trust_anchor(self) -> None:
        fingerprint, public_key, gnupg_home = self.prepare_key()
        self.assertRegex(fingerprint, r"^[A-F0-9]{40}$")
        result = subprocess.run(
            ["gpg", "--batch", "--homedir", str(gnupg_home),
             "--with-colons", "--list-secret-keys"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        self.assertIn(fingerprint, result.stdout)
        self.assertTrue(public_key.is_file())

    def test_tagged_release_fails_closed_without_persistent_key(self) -> None:
        result = self.run_prepare(GITHUB_REF="refs/tags/v0.1.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tagged releases require", result.stderr)
        self.assertFalse((self.key_dir / "private.asc").exists())

    def install_grub_build_stubs(self) -> Path:
        config_capture = self.root / "captured-grub.cfg"
        args_capture = self.root / "grub-mkimage-args.txt"
        scripts = {
            "grub-mkimage": """#!/bin/sh
set -eu
output=
config=
pubkey=
args=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output) output="$2"; shift 2 ;;
    --config) config="$2"; shift 2 ;;
    --pubkey) pubkey="$2"; shift 2 ;;
    --directory|--format|--prefix|--compression) shift 2 ;;
    *) args="$args $1"; shift ;;
  esac
done
cp "$config" "$GRUB_TEST_CONFIG"
cp "$pubkey" "$GRUB_TEST_PUBKEY"
printf '%s\\n' "$args" > "$GRUB_TEST_ARGS"
printf 'MZ\\000AuraTestEFI' > "$output"
""",
            "sbsign": """#!/bin/sh
set -eu
output=
input=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output) output="$2"; shift 2 ;;
    --key|--cert) shift 2 ;;
    *) input="$1"; shift ;;
  esac
done
cp "$input" "$output"
""",
            "sbverify": """#!/bin/sh
case " $* " in
  *" --list "*) printf '%s\\n' 'signature 1' ;;
esac
exit 0
""",
        }
        for name, content in scripts.items():
            path = self.bin_dir / name
            path.write_text(content, encoding="utf-8")
            path.chmod(0o755)
        self.stub_paths = (config_capture, args_capture)
        return config_capture

    def test_builder_embeds_signature_policy_and_signs_the_grub_efi_image(self) -> None:
        fingerprint, public_key, gnupg_home = self.prepare_key()
        config_capture = self.install_grub_build_stubs()
        args_capture = self.stub_paths[1]
        output_dir = self.root / "signed-grub"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.bin_dir}:{env['PATH']}",
                "TARGET_ARCH": "x86_64",
                "GRUB_TEST_CONFIG": str(config_capture),
                "GRUB_TEST_PUBKEY": str(self.root / "captured-pubkey.gpg"),
                "GRUB_TEST_ARGS": str(args_capture),
                "AURA_UEFI_SECURE_BOOT_PRIVATE_KEY_FILE": str(self.uefi_key),
                "AURA_UEFI_SECURE_BOOT_CERT_FILE": str(self.uefi_cert),
                "AURA_GRUB_PUBLIC_KEY_FILE": str(public_key),
                "AURA_GRUB_SIGNING_GNUPGHOME": str(gnupg_home),
                "AURA_GRUB_SIGNING_KEY_ID": fingerprint,
                "AURA_GRUB_MKIMAGE_BIN": str(self.bin_dir / "grub-mkimage"),
            }
        )
        result = subprocess.run(
            ["bash", str(BUILDER), str(self.rootfs), str(output_dir)],
            cwd=ROOT, env=env, check=False, capture_output=True,
            text=True, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        embedded = config_capture.read_text(encoding="utf-8")
        self.assertIn("set check_signatures=enforce", embedded)
        self.assertIn("search --no-floppy --label AURA_ROOTFS --set=root", embedded)
        self.assertIn("configfile /boot/grub/aura-grub.cfg", embedded)
        self.assertNotIn("menuentry", embedded)

        menu_path = output_dir / "aura-grub.cfg"
        menu = menu_path.read_text(encoding="utf-8")
        self.assertIn("menuentry 'Aura OS (current)'", menu)
        self.assertIn("menuentry 'Aura OS (fallback)'", menu)
        self.assertIn("systemd.unit=aura-recovery.target", menu)
        self.assertNotIn("password_pbkdf2", menu)
        self.assertIn("--unrestricted", menu)
        self.assertIn("probe --set=root_uuid --fs-uuid", menu)
        self.assertNotIn("grubenv", menu)
        subprocess.run(
            ["gpgv", "--keyring", str(output_dir / "grub-trusted-key.gpg"),
             str(menu_path) + ".sig", str(menu_path)],
            check=True, capture_output=True, timeout=15,
        )
        args = args_capture.read_text(encoding="utf-8")
        self.assertIn("pgp", args)
        self.assertIn("gcry_rsa", args)
        self.assertIn("gcry_sha256", args)
        self.assertIn("configfile", args)
        self.assertIn("--disable-cli", args)
        self.assertEqual(
            (self.root / "captured-pubkey.gpg").read_bytes(),
            public_key.read_bytes(),
        )
        self.assertEqual(
            (output_dir / "grub-trusted-key.gpg").read_bytes(),
            public_key.read_bytes(),
        )
        signed = output_dir / "BOOTX64.EFI"
        self.assertTrue(signed.is_file())
        self.assertTrue(Path(str(signed) + ".secureboot.txt").is_file())
        self.assertIn(f"GRUB verification key fingerprint: {fingerprint}",
                      Path(str(signed) + ".provenance.txt").read_text(encoding="utf-8"))

    def create_signed_installed_root(self) -> tuple[Path, str, Path, dict[str, Path]]:
        fingerprint, public_key, gnupg_home = self.prepare_key()
        installed_root = self.root / "installed-root"
        (installed_root / "etc/aura-kernel").mkdir(parents=True)
        (installed_root / "etc/aura-kernel/secureboot").write_text(
            "enabled\\n", encoding="ascii"
        )
        trusted_key = (
            installed_root / "usr/share/aura-kernel/secureboot/grub-trusted-key.gpg"
        )
        trusted_key.parent.mkdir(parents=True)
        trusted_key.write_bytes(public_key.read_bytes())

        payloads = {
            "boot/grub/aura-grub.cfg": b"set timeout=5\\n",
            "boot/vmlinuz-aura-current": b"current kernel payload\\n",
            "boot/vmlinuz-aura-fallback": b"fallback kernel payload\\n",
            "boot/aura-initramfs-current.cpio.gz": b"current initramfs payload\\n",
            "boot/aura-initramfs-fallback.cpio.gz": b"fallback initramfs payload\\n",
        }
        paths: dict[str, Path] = {}
        for relative, content in payloads.items():
            payload = installed_root / "boot" / Path(relative).relative_to("boot")
            payload.parent.mkdir(parents=True, exist_ok=True)
            payload.write_bytes(content)
            signature = Path(str(payload) + ".sig")
            subprocess.run(
                [
                    "gpg", "--batch", "--homedir", str(gnupg_home),
                    "--local-user", fingerprint, "--digest-algo", "SHA256",
                    "--detach-sign", "--output", str(signature), str(payload),
                ],
                check=True, capture_output=True, timeout=30,
            )
            paths[relative] = payload
        return installed_root, fingerprint, gnupg_home, paths

    def run_secure_menu_validation(self, installed_root: Path) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["AURA_ROOT"] = str(installed_root)
        return subprocess.run(
            ["sh", str(UPDATE_GRUB_MENU)],
            cwd=ROOT, env=env, check=False, capture_output=True,
            text=True, timeout=30,
        )

    def test_installed_update_hook_accepts_all_signed_grub_boot_assets(self) -> None:
        installed_root, _, _, _ = self.create_signed_installed_root()
        result = self.run_secure_menu_validation(installed_root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Validated signed GRUB menu", result.stdout)

    def test_installed_update_hook_rejects_modified_menu_kernel_and_initramfs(self) -> None:
        installed_root, _, _, paths = self.create_signed_installed_root()
        for relative, payload in paths.items():
            with self.subTest(payload=relative):
                original = payload.read_bytes()
                try:
                    payload.write_bytes(original + b"tampered")
                    result = self.run_secure_menu_validation(installed_root)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(
                        "BAD signature" in result.stderr or
                        "signature" in result.stderr.lower(),
                        result.stdout + result.stderr,
                    )
                finally:
                    payload.write_bytes(original)

    def test_installed_update_hook_rejects_missing_current_initramfs_signature(self) -> None:
        installed_root, _, _, paths = self.create_signed_installed_root()
        signature = Path(str(paths["boot/aura-initramfs-current.cpio.gz"]) + ".sig")
        signature.unlink()
        result = self.run_secure_menu_validation(installed_root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("signed current initramfs alias or detached signature is missing", result.stderr)

    def test_container_toolchain_pins_matching_grub_214_tools_and_modules(self) -> None:
        helper = (ROOT / "scripts/build-grub-image-in-container.sh").read_text(encoding="utf-8")
        self.assertIn('GRUB_VERSION="${AURA_GRUB_TOOLCHAIN_VERSION:-2.14-5}"', helper)
        self.assertIn('"grub2-common=$GRUB_VERSION"', helper)
        self.assertIn('"grub-efi-amd64-bin=$GRUB_VERSION"', helper)
        self.assertIn('"grub-efi-arm64-bin:arm64=$GRUB_VERSION"', helper)
        self.assertIn("configfile", helper)
        self.assertIn('grep -Fq -- "--disable-cli"', helper)
        self.assertIn('--disable-cli', helper)
        self.assertIn('--disable-shim-lock', helper)
        self.assertIn('dpkg-deb -x "$arm64_package"', helper)

        command_marker = "sh -eu -c '"
        command_start = helper.index(command_marker) + len(command_marker)
        command_start = helper.index("\n", command_start) + 1
        command_end = helper.rfind("\n  '", command_start)
        self.assertGreater(command_end, command_start, "could not locate the end of the container shell command")
        container_command = helper[command_start:command_end]
        syntax = subprocess.run(
            ["sh", "-n"],
            input=container_command,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stdout + syntax.stderr)

    def test_builder_rejects_an_architecture_outside_the_validated_scope(self) -> None:
        result = subprocess.run(
            ["bash", str(BUILDER), str(self.rootfs), str(self.root / "out")],
            cwd=ROOT, env={**os.environ, "TARGET_ARCH": "riscv64"},
            check=False, capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only for x86_64 and aarch64", result.stderr)


if __name__ == "__main__":
    unittest.main()
