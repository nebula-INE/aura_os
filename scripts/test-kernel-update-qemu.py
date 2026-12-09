#!/usr/bin/env python3
"""Exercise a signed APT kernel upgrade and first boot in an installed QEMU guest."""

from __future__ import annotations

import argparse
import base64
import functools
import http.server
import os
import runpy
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import pexpect


ROOT = Path(__file__).resolve().parents[1]
USERNAME = "auraci"
PASSWORD = "Aura-CI-Only-2026!"


def require_file(path: Path, description: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"required {description} is missing or empty: {path}")


def firmware_vars(architecture: str, secure_boot: bool) -> Path:
    if secure_boot:
        value = os.environ.get("AURA_QEMU_SECURE_BOOT_VARS_FILE", "")
        if not value:
            raise RuntimeError("AURA_QEMU_SECURE_BOOT_VARS_FILE is required for Secure Boot")
        path = Path(value)
    elif architecture == "x86_64":
        path = Path(os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd"))
    elif architecture == "aarch64":
        path = Path(os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd"))
    else:
        path = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    require_file(path, "QEMU UEFI variables template")
    return path


def login(child: pexpect.spawn, *, timeout: int = 360) -> None:
    child.expect("AURA_ROOT_DEVICE_MATCHED", timeout=timeout)
    child.expect(r"login:\s*", timeout=120)
    child.sendline(USERNAME)
    child.expect(r"Password:\s*", timeout=60)
    child.sendline(PASSWORD)
    child.expect(r"[$#] ", timeout=90)


def run_sudo_script(
    child: pexpect.spawn,
    script: str,
    marker: str,
    *,
    timeout: int,
) -> None:
    command = (
        "sudo -S -p 'AURA_KERNEL_UPDATE_SUDO_PASSWORD:' sh -eu -c "
        + shlex.quote(script)
    )
    child.sendline(command)
    child.expect("AURA_KERNEL_UPDATE_SUDO_PASSWORD:", timeout=30)
    child.sendline(PASSWORD)
    child.expect(marker, timeout=timeout)
    child.expect(r"[$#] ", timeout=60)


def start_repository_server(repository: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(repository), **kwargs)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arch", required=True, choices=("x86_64", "aarch64", "riscv64"))
    parser.add_argument("--disk", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument(
        "--secure-boot",
        action="store_true",
        help="boot the installed guest with the enrolled QEMU Secure Boot identity",
    )
    args = parser.parse_args()

    if args.secure_boot and args.arch == "riscv64":
        parser.error("installed-system Secure Boot is not supported for riscv64")
    disk = args.disk.resolve()
    repository = args.repository.resolve()
    require_file(disk, "installed Aura QEMU disk")
    require_file(repository / "aura-kernel-archive-keyring.gpg", "disposable dearmored APT trust key")
    require_file(repository / "dists/stable/InRelease", "signed APT InRelease metadata")
    require_file(repository / "KERNEL-RELEASE.txt", "candidate kernel release metadata")
    require_file(repository / "KERNEL-PACKAGE-VERSION.txt", "candidate package version metadata")
    candidate_release = (repository / "KERNEL-RELEASE.txt").read_text(encoding="ascii").strip()
    candidate_package_version = (
        repository / "KERNEL-PACKAGE-VERSION.txt"
    ).read_text(encoding="ascii").strip()
    trust_key_b64 = base64.b64encode(
        (repository / "aura-kernel-archive-keyring.gpg").read_bytes()
    ).decode("ascii")
    if not candidate_release or not candidate_package_version:
        raise RuntimeError("candidate package metadata is empty")

    harness = runpy.run_path(
        str(ROOT / "scripts/test-installer-qemu.py"),
        run_name="aura_kernel_update_harness",
    )
    spawn_qemu = harness["spawn_qemu"]
    report_serial_log_tail = harness["report_serial_log_tail"]
    log_dir: Path = harness["LOG_DIR"]
    log_dir.mkdir(parents=True, exist_ok=True)

    server, port = start_repository_server(repository)
    try:
        stage_log = log_dir / f"aura-{args.arch}-apt-kernel-update-stage.log"
        vars_template = firmware_vars(args.arch, args.secure_boot)
        child = spawn_qemu(
            args.arch,
            disk,
            vars_template,
            iso=None,
            log_path=stage_log,
            timeout=480,
            secure_boot=args.secure_boot,
        )
        try:
            login(child)
            deb_arch = {"x86_64": "amd64", "aarch64": "arm64", "riscv64": "riscv64"}[
                args.arch
            ]
            update_script = f"""set -eu
export DEBIAN_FRONTEND=noninteractive
repo_url='http://10.0.2.2:{port}'
backup=/run/aura-kernel-update-apt-backup
mkdir -p "$backup"
restore_sources() {{
  for saved in "$backup"/*; do
    [ -f "$saved" ] || continue
    mv "$saved" "/etc/apt/sources.list.d/$(basename "$saved")"
  done
  if [ -f "$backup/sources.list" ]; then
    mv "$backup/sources.list" /etc/apt/sources.list
  fi
  rm -rf "$backup"
}}
trap restore_sources EXIT HUP INT TERM
if [ -f /etc/apt/sources.list ]; then
  mv /etc/apt/sources.list "$backup/sources.list"
fi
for source in /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
  [ -f "$source" ] || continue
  mv "$source" "$backup/$(basename "$source")"
done
printf '%s' {shlex.quote("{trust_key_b64}")} | base64 --decode > /usr/share/keyrings/aura-kernel-update-test.gpg
chmod 0644 /usr/share/keyrings/aura-kernel-update-test.gpg
printf 'deb [arch={deb_arch} signed-by=/usr/share/keyrings/aura-kernel-update-test.gpg] %s stable main\\n' "$repo_url" > /etc/apt/sources.list.d/aura-kernel-update-test.list
apt-get update -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false
apt-get upgrade --yes --with-new-pkgs
old_version="$(cat /var/lib/aura-kernel/known-good)"
new_version="$(cat /usr/share/aura-kernel/current-version)"
test -n "$old_version" && test -n "$new_version"
test "$new_version" = {shlex.quote(candidate_release)}
test "$new_version" != "$old_version"
test "$(cat /var/lib/aura-kernel/pending)" = "$new_version"
test -s "/boot/vmlinuz-aura-$new_version"
dpkg-query -W "aura-kernel-image-$new_version" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
if [ "{args.arch}" != riscv64 ]; then
  test -s "/boot/aura-initramfs-$new_version.cpio.gz"
fi
rm -f /etc/apt/sources.list.d/aura-kernel-update-test.list
restore_sources
trap - EXIT HUP INT TERM
echo "AURA_KERNEL_APT_UPDATE_STAGED old=$old_version new=$new_version"
"""
            run_sudo_script(
                child,
                update_script,
                "AURA_KERNEL_APT_UPDATE_STAGED",
                timeout=900,
            )
            child.sendline(
                "sudo -S -p 'AURA_KERNEL_UPDATE_REBOOT_PASSWORD:' systemctl reboot"
            )
            child.expect("AURA_KERNEL_UPDATE_REBOOT_PASSWORD:", timeout=30)
            child.sendline(PASSWORD)
            child.expect(pexpect.EOF, timeout=180)
            child.close()
            if child.exitstatus not in (0, None):
                raise RuntimeError(
                    f"{args.arch} QEMU did not stop after the staged kernel update; see {stage_log}"
                )
        except Exception:
            if child.logfile:
                child.logfile.flush()
            child.close(force=True)
            report_serial_log_tail(stage_log)
            raise
        finally:
            if child.logfile:
                child.logfile.close()

        boot_log = log_dir / f"aura-{args.arch}-apt-kernel-update-boot.log"
        boot_child = spawn_qemu(
            args.arch,
            disk,
            vars_template,
            iso=None,
            log_path=boot_log,
            timeout=480,
            secure_boot=args.secure_boot,
        )
        try:
            login(boot_child)
            verify_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
test "$(uname -r)" = "$candidate"
test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
test "$(cat /var/lib/aura-kernel/known-good)" = "$candidate"
test ! -e /var/lib/aura-kernel/pending
test -s "/boot/vmlinuz-aura-$candidate"
dpkg-query -W "aura-kernel-image-$candidate" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
echo "AURA_KERNEL_APT_UPDATE_BOOT_CONFIRMED kernel=$(uname -r)"
"""
            run_sudo_script(
                boot_child,
                verify_script,
                "AURA_KERNEL_APT_UPDATE_BOOT_CONFIRMED",
                timeout=90,
            )
            boot_child.sendline(
                "sudo -S -p 'AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:' poweroff --force --force"
            )
            boot_child.expect("AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:", timeout=30)
            boot_child.sendline(PASSWORD)
            boot_child.expect(pexpect.EOF, timeout=120)
            boot_child.close()
            if boot_child.exitstatus not in (0, None):
                raise RuntimeError(
                    f"{args.arch} QEMU did not shut down after confirming the updated kernel; "
                    f"see {boot_log}"
                )
        except Exception:
            if boot_child.logfile:
                boot_child.logfile.flush()
            boot_child.close(force=True)
            report_serial_log_tail(boot_log)
            raise
        finally:
            if boot_child.logfile:
                boot_child.logfile.close()
    finally:
        server.shutdown()
        server.server_close()

    print(
        f"Aura {args.arch}: signed apt-get update/upgrade installed "
        f"{candidate_release} and the first boot confirmed it."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, pexpect.ExceptionPexpect, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
