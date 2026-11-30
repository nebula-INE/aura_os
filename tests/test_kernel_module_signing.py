from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "scripts/verify-kernel-modules.sh"


class KernelModuleSignatureVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.module_root = self.root / "modules"
        (self.module_root / "kernel/drivers").mkdir(parents=True)
        self.certificate = self.root / "certificate.pem"
        subprocess.run(
            ["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-sha256", "-days", "30", "-keyout", str(self.root / "key.pem"),
             "-out", str(self.certificate), "-subj", "/CN=Aura OS module test/"],
            check=True, capture_output=True, timeout=30,
        )
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        modinfo = self.bin_dir / "modinfo"
        modinfo.write_text(
            """#!/bin/sh
field=
file=
while [ "$#" -gt 0 ]; do
  case "$1" in
    -F) shift; field="$1" ;;
    *) file="$1" ;;
  esac
  shift
done
case "$file" in
  *unsigned*) exit 1 ;;
  *wrong-signer*)
    [ "$field" = signer ] && printf '%s\\n' 'Untrusted signer'
    [ "$field" = sig_id ] && printf '%s\\n' 'PKCS#7'
    [ "$field" = sig_hashalgo ] && printf '%s\\n' 'sha256'
    ;;
  *)
    [ "$field" = signer ] && printf '%s\\n' 'Aura OS module test'
    [ "$field" = sig_id ] && printf '%s\\n' 'PKCS#7'
    [ "$field" = sig_hashalgo ] && printf '%s\\n' 'sha256'
    ;;
esac
""",
            encoding="utf-8",
        )
        modinfo.chmod(0o755)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_verify(self, report: Path) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}:{env['PATH']}"
        return subprocess.run(
            ["bash", str(VERIFY), str(self.module_root), str(self.certificate), str(report)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
        )

    def test_accepts_modules_signed_by_the_expected_certificate(self) -> None:
        (self.module_root / "kernel/drivers/test-driver.ko").write_bytes(b"module")
        (self.module_root / "kernel/drivers/second.ko").write_bytes(b"module")
        report = self.root / "report.txt"
        result = self.run_verify(report)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = report.read_text(encoding="utf-8")
        self.assertIn("Certificate signer: Aura OS module test", content)
        self.assertIn("Signed modules: 2", content)
        self.assertIn("signature=PKCS#7", content)

    def test_rejects_unsigned_modules(self) -> None:
        (self.module_root / "kernel/drivers/unsigned.ko").write_bytes(b"module")
        result = self.run_verify(self.root / "report.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsigned or has an unexpected signer", result.stderr)

    def test_rejects_modules_signed_by_another_key(self) -> None:
        (self.module_root / "kernel/drivers/wrong-signer.ko").write_bytes(b"module")
        result = self.run_verify(self.root / "report.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected signer", result.stderr)

    def test_records_zero_modules_without_claiming_a_module_signature(self) -> None:
        report = self.root / "report.txt"
        result = self.run_verify(report)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Signed modules: 0", report.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
