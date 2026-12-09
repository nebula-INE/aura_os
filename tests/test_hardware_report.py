from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "system/base/installer/hardware-report.sh"


class HardwareReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.out_dir = self.base / "run"
        self.proc = self.base / "proc"
        self.sys = self.base / "sys"
        self.bin_dir = self.base / "bin"
        for path in (self.out_dir, self.proc, self.sys, self.bin_dir):
            path.mkdir(parents=True)

        production = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(production.count("OUT_DIR=/run"), 1)
        self.assertEqual(production.count("PROC_ROOT=/proc"), 1)
        self.assertEqual(production.count("SYS_ROOT=/sys"), 1)
        production = production.replace("OUT_DIR=/run", f"OUT_DIR={self.out_dir}")
        production = production.replace("PROC_ROOT=/proc", f"PROC_ROOT={self.proc}")
        production = production.replace("SYS_ROOT=/sys", f"SYS_ROOT={self.sys}")
        fixed_path = "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        self.assertEqual(production.count(fixed_path), 1)
        production = production.replace(
            fixed_path,
            f"PATH={self.bin_dir}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        )
        self.script = self.base / "hardware-report.sh"
        self.script.write_text(production, encoding="utf-8")

        self._write_command(
            "findmnt",
            'case " $* " in *" --mountpoint "*) printf "%s\\n" "${MOCK_RUN_FS:-tmpfs}" ;; *) printf "ext4\\ntmpfs\\n" ;; esac\n',
        )
        self._write_command(
            "lsblk",
            'printf "KNAME TYPE SIZE TRAN VENDOR MODEL RO\\nsda disk 64G usb Example MockDisk 0\\n"\n',
        )

        (self.proc / "cpuinfo").write_text(
            "processor : 0\nModel : Aura Test CPU\nSerial : SHOULD_NOT_APPEAR\n",
            encoding="utf-8",
        )
        (self.proc / "meminfo").write_text("MemTotal: 4096000 kB\nMemFree: 1000000 kB\n")
        (self.proc / "version").write_text("Linux version test\n")
        (self.proc / "asound").mkdir()
        (self.proc / "asound/cards").write_text(" 0 [TestAudio ]: Test - Test Audio\n")

        (self.sys / "firmware/efi").mkdir(parents=True)
        dmi = self.sys / "class/dmi/id"
        dmi.mkdir(parents=True)
        (dmi / "sys_vendor").write_text("Aura Test Vendor\n")
        (dmi / "product_name").write_text("Physical Test Platform\n")
        (dmi / "product_serial").write_text("MUST_NOT_BE_COLLECTED\n")

        usb = self.sys / "bus/usb/devices/1-1"
        usb.mkdir(parents=True)
        (usb / "idVendor").write_text("1234\n")
        (usb / "idProduct").write_text("abcd\n")
        (usb / "manufacturer").write_text("USB Test Maker\n")
        (usb / "product").write_text("USB Test Keyboard\n")
        (usb / "serial").write_text("USB_SERIAL_MUST_NOT_BE_COLLECTED\n")

        pci = self.sys / "bus/pci/devices/0000:00:01.0"
        pci.mkdir(parents=True)
        (pci / "vendor").write_text("0x1234\n")
        (pci / "device").write_text("0xabcd\n")
        (pci / "class").write_text("0x030000\n")
        driver = self.sys / "bus/pci/drivers/aura-test-gpu"
        driver.mkdir(parents=True)
        (pci / "driver").symlink_to(driver)

        net = self.sys / "class/net/eth-test"
        net.mkdir(parents=True)
        (net / "operstate").write_text("up\n")
        (net / "address").write_text("de:ad:be:ef:00:01\n")

        input_device = self.sys / "class/input/input0"
        input_device.mkdir(parents=True)
        (input_device / "name").write_text("Test USB Keyboard\n")

        connector = self.sys / "class/drm/card0-HDMI-A-1"
        connector.mkdir(parents=True)
        (connector / "status").write_text("connected\n")

        sound = self.sys / "class/sound/card0"
        sound.mkdir(parents=True)

        self.env = os.environ.copy()
        self.env["MOCK_RUN_FS"] = "tmpfs"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_command(self, name: str, body: str) -> None:
        path = self.bin_dir / name
        path.write_text("#!/bin/sh\nset -eu\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def test_report_is_private_checksummed_and_excludes_sensitive_identifiers(self) -> None:
        result = subprocess.run(
            ["/bin/sh", str(self.script)],
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "AURA_HARDWARE_REPORT_READY")
        reports = list(self.out_dir.glob("aura-hardware-*/hardware-report.txt"))
        self.assertEqual(len(reports), 1, reports)
        report = reports[0]
        checksum = Path(f"{report}.sha256")
        self.assertTrue(report.is_file())
        self.assertTrue(checksum.is_file())
        self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(report.parent.stat().st_mode), 0o700)

        payload = report.read_text(encoding="utf-8")
        report_source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("lsblk --noheadings --output KNAME,TYPE,SIZE,TRAN,VENDOR,MODEL,RO", report_source)
        self.assertIn("findmnt --noheadings --output FSTYPE", report_source)
        self.assertNotIn("MOUNTPOINTS", report_source)
        self.assertNotIn("--output TARGET", report_source)

        self.assertIn("Architecture:", payload)
        self.assertIn("Aura Test CPU", payload)
        self.assertIn("Physical Test Platform", payload)
        self.assertIn("vendor=1234 product=abcd", payload)
        self.assertIn("driver=aura-test-gpu", payload)
        self.assertIn("eth-test state=up", payload)
        self.assertIn("Test USB Keyboard", payload)
        self.assertIn("HDMI-A-1", payload)
        self.assertNotIn("SHOULD_NOT_APPEAR", payload)
        self.assertNotIn("MUST_NOT_BE_COLLECTED", payload)
        self.assertNotIn("USB_SERIAL_MUST_NOT_BE_COLLECTED", payload)
        self.assertNotIn("de:ad:be:ef:00:01", payload)

        expected = hashlib.sha256(report.read_bytes()).hexdigest()
        self.assertEqual(checksum.read_text(encoding="utf-8").split()[0], expected)

    def test_refuses_to_write_when_run_is_not_tmpfs(self) -> None:
        self.env["MOCK_RUN_FS"] = "ext4"
        result = subprocess.run(
            ["/bin/sh", str(self.script)],
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a verified tmpfs", result.stderr)
        self.assertEqual(list(self.out_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
