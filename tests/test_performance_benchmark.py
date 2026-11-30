from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/aura-benchmark.sh"


class AuraBenchmarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.proc = self.root / "proc"
        self.bin = self.root / "bin"
        self.io = self.root / "io"
        self.proc.mkdir()
        self.bin.mkdir()
        self.io.mkdir()
        (self.proc / "123").mkdir()
        (self.proc / "456").mkdir()
        (self.proc / "meminfo").write_text(
            "MemTotal:       1024000 kB\nMemAvailable:    512000 kB\n",
            encoding="ascii",
        )
        (self.proc / "stat").write_text(
            "cpu 100 0 50 850 0 0 0 0 0 0\n",
            encoding="ascii",
        )
        (self.proc / "loadavg").write_text("0.10 0.20 0.30 1/100 1234\n", encoding="ascii")
        (self.proc / "uptime").write_text("123.45 100.00\n", encoding="ascii")
        (self.proc / "cpuinfo").write_text(
            "processor : 0\nHardware : Aura QEMU test CPU\n",
            encoding="ascii",
        )
        self.os_release = self.root / "os-release"
        self.os_release.write_text('PRETTY_NAME="Aura OS Test"\n', encoding="utf-8")
        self._stub(
            "sleep",
            "#!/bin/sh\nexit 0\n",
        )
        self._stub(
            "systemctl",
            "#!/bin/sh\nprintf 'one.service loaded active running One\\ntwo.service loaded active running Two\\n'\n",
        )
        self._stub(
            "systemd-analyze",
            "#!/bin/sh\nprintf 'Startup finished in 1.000s (kernel) + 2.000s (userspace) = 3.000s graphical.target reached after 2.500s in userspace.\\n'\n",
        )
        self.env = os.environ.copy()
        self.env.update(
            {
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "AURA_BENCHMARK_PROC_ROOT": str(self.proc),
                "AURA_BENCHMARK_OS_RELEASE_FILE": str(self.os_release),
                "LC_ALL": "C",
            }
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _stub(self, name: str, content: str) -> None:
        path = self.bin / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_capture_writes_private_tsv_without_touching_system_files(self) -> None:
        report = self.root / "snapshot.tsv"
        result = self._run("capture", str(report), "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(report.stat().st_mode & 0o777, 0o600)
        content = report.read_text(encoding="utf-8")
        self.assertIn("# aura-benchmark-v1", content)
        self.assertIn("os_name\tAura OS Test", content)
        self.assertIn("memory_total_kib\t1024000", content)
        self.assertIn("memory_available_avg_kib\t512000", content)
        self.assertIn("running_processes\t2", content)
        self.assertIn("active_services\t2", content)
        self.assertIn("boot_total_seconds\t3.000", content)
        self.assertIn("cpu_busy_pct\tunavailable", content)
        self.assertFalse(list(self.io.glob("aura-benchmark.*")))

    def test_capture_refuses_to_overwrite_an_existing_report(self) -> None:
        report = self.root / "existing.tsv"
        report.write_text("keep me\n", encoding="utf-8")
        result = self._run("capture", str(report), "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report.read_text(encoding="utf-8"), "keep me\n")
        self.assertIn("refusing to overwrite", result.stderr)

    def test_optional_io_test_is_temporary_and_reported(self) -> None:
        report = self.root / "io.tsv"
        result = self._run("capture", str(report), "1", "1", str(self.io))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = report.read_text(encoding="utf-8")
        self.assertRegex(content, r"write_mib_per_second\t[0-9]+[.][0-9]+")
        self.assertEqual(list(self.io.iterdir()), [])

    def test_compare_reports_relative_changes_and_directions(self) -> None:
        baseline = self.root / "baseline.tsv"
        candidate = self.root / "candidate.tsv"
        baseline.write_text(
            "# aura-benchmark-v1\nmetric\tvalue\n"
            "memory_available_avg_kib\t500000\n"
            "cpu_busy_pct\t5\n"
            "boot_total_seconds\t10\n"
            "write_mib_per_second\t100\n",
            encoding="utf-8",
        )
        candidate.write_text(
            "# aura-benchmark-v1\nmetric\tvalue\n"
            "memory_available_avg_kib\t600000\n"
            "cpu_busy_pct\t4\n"
            "boot_total_seconds\t8\n"
            "write_mib_per_second\t120\n",
            encoding="utf-8",
        )
        result = self._run("compare", str(baseline), str(candidate))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("memory_available_avg_kib", result.stdout)
        self.assertIn("improved", result.stdout)
        self.assertIn("cpu_busy_pct", result.stdout)
        self.assertIn("write_mib_per_second", result.stdout)

    def test_compare_rejects_different_architectures(self) -> None:
        baseline = self.root / "baseline-arch.tsv"
        candidate = self.root / "candidate-arch.tsv"
        baseline.write_text(
            "# aura-benchmark-v1\\nmetric\\tvalue\\narchitecture\\tx86_64\\n",
            encoding="utf-8",
        )
        candidate.write_text(
            "# aura-benchmark-v1\\nmetric\\tvalue\\narchitecture\\taarch64\\n",
            encoding="utf-8",
        )
        result = self._run("compare", str(baseline), str(candidate))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different architectures", result.stderr)

    def test_shell_syntax_is_valid(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(SCRIPT)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
