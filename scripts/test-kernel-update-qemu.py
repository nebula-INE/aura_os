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
    parser.add_argument(
        "--failure-injection",
        action="store_true",
        help=(
            "after a signed APT upgrade, force the non-Secure-Boot one-shot candidate "
            "to fail or simulate selecting the signed Secure Boot fallback"
        ),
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
printf '%s' {shlex.quote(trust_key_b64)} | base64 --decode > /usr/share/keyrings/aura-kernel-update-test.gpg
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
            if args.failure_injection:
                if args.secure_boot:
                    # The signed GRUB path deliberately has no mutable grubenv.
                    # Simulate the operator selecting the signed fallback slot
                    # after the candidate cannot be used.
                    failure_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$candidate"
test "$(cat /var/lib/aura-kernel/pending)" = "$candidate"
test -s /boot/vmlinuz-aura-fallback
test -s /boot/vmlinuz-aura-fallback.sig
test -s /boot/aura-initramfs-fallback.cpio.gz
test -s /boot/aura-initramfs-fallback.cpio.gz.sig
install -m 0644 /boot/vmlinuz-aura-fallback /boot/vmlinuz-aura-current
install -m 0644 /boot/vmlinuz-aura-fallback.sig /boot/vmlinuz-aura-current.sig
install -m 0644 /boot/aura-initramfs-fallback.cpio.gz /boot/aura-initramfs-current.cpio.gz
install -m 0644 /boot/aura-initramfs-fallback.cpio.gz.sig /boot/aura-initramfs-current.cpio.gz.sig
echo AURA_KERNEL_APT_MANUAL_FALLBACK_SELECTED
"""
                    marker = "AURA_KERNEL_APT_MANUAL_FALLBACK_SELECTED"
                else:
                    # The one-shot candidate entry is still queued by package
                    # activation. Give only that entry an invalid root UUID;
                    # the saved GRUB default remains the known-good kernel.
                    failure_script = f"""set -eu
source_candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$source_candidate"
test "$(cat /var/lib/aura-kernel/pending)" = "$source_candidate"
# Reuse the real APT-installed kernel payload but stage it under a temporary
# release identity. This follows the already-proven installed rollback path.
candidate="$source_candidate-rollback-test"
source_config="/usr/share/aura-kernel/$source_candidate.conf"
test -s "$source_config"
arch="$(sed -n 's/^AURA_KERNEL_ARCH=//p' "$source_config")"
mode="$(sed -n 's/^AURA_INITRAMFS_MODE=//p' "$source_config")"
modules="$(sed -n 's/^AURA_KERNEL_MODULES=//p' "$source_config")"
test -n "$arch" && test -n "$mode" && test -n "$modules"
cp "/boot/vmlinuz-aura-$source_candidate" "/boot/vmlinuz-aura-$candidate"
if [ "$mode" = external ]; then
  cp "/boot/aura-initramfs-$source_candidate.cpio.gz" "/boot/aura-initramfs-$candidate.cpio.gz"
fi
printf 'AURA_KERNEL_ARCH=%s\\nAURA_INITRAMFS_MODE=%s\\nAURA_KERNEL_MODULES=%s\\n' \\
  "$arch" "$mode" "$modules" > "/usr/share/aura-kernel/$candidate.conf"
printf '%s\\n' "$candidate" > /usr/share/aura-kernel/current-version
/usr/lib/aura-kernel/activate-kernel
root_uuid="$(findmnt -n -o UUID /)"
bad_uuid=00000000-0000-4000-8000-000000000000
test "$root_uuid" != "$bad_uuid"
sed -i "/menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {{/,/^}}/ s/root=UUID=$root_uuid/root=UUID=$bad_uuid/" /boot/grub/grub.cfg
grep -A 6 -F "menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {{" /boot/grub/grub.cfg | grep -F "root=UUID=$bad_uuid" >/dev/null
grub_state="$(grub-editenv /boot/grub/grubenv list)"
printf '%s\\n' "$grub_state" | grep -Fx "saved_entry=aura-$old" >/dev/null
printf '%s\\n' "$grub_state" | grep -Fx "next_entry=aura-$candidate" >/dev/null
cmp -s "/boot/vmlinuz-aura-$candidate" "/boot/vmlinuz-aura-$source_candidate"
echo AURA_KERNEL_APT_CANDIDATE_FAILURE_INJECTED
"""
                    marker = "AURA_KERNEL_APT_CANDIDATE_FAILURE_INJECTED"
                run_sudo_script(child, failure_script, marker, timeout=90)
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

        if args.failure_injection:
            if not args.secure_boot:
                failed_log = log_dir / f"aura-{args.arch}-apt-kernel-rollback-failed.log"
                failed_child = spawn_qemu(
                    args.arch,
                    disk,
                    vars_template,
                    iso=None,
                    log_path=failed_log,
                    timeout=240,
                    secure_boot=False,
                )
                try:
                    failed_result = failed_child.expect(
                        [
                            "ERROR: no ext4 block device matched root=UUID after 10 seconds",
                            "aura-os login:",
                            "Kernel panic",
                            pexpect.EOF,
                        ],
                        timeout=220,
                    )
                    if failed_result == 0:
                        # The failed initramfs stopped at the expected root lookup error.
                        # A fresh QEMU process below must then boot the saved known-good slot.
                        failed_child.close(force=True)
                    elif failed_result == 1:
                        # Some firmware/GRUB configurations immediately continue to the
                        # saved known-good slot after the one-shot candidate fails. Prove
                        # that the login prompt belongs to that known-good kernel.
                        failed_child.sendline(USERNAME)
                        failed_child.expect(r"Password:\\s*", timeout=60)
                        failed_child.sendline(PASSWORD)
                        failed_child.expect(r"[$#] ", timeout=90)
                        run_sudo_script(
                            failed_child,
                            """set -eu
known_good="$(cat /var/lib/aura-kernel/known-good)"
test -n "$known_good"
test "$(uname -r)" = "$known_good"
test ! -e /var/lib/aura-kernel/pending
echo AURA_KERNEL_APT_AUTOMATIC_FALLBACK_CONFIRMED
""",
                            "AURA_KERNEL_APT_AUTOMATIC_FALLBACK_CONFIRMED",
                            timeout=60,
                        )
                        failed_child.sendline(
                            "sudo -S -p 'AURA_KERNEL_UPDATE_POWEROFF_PASSWORD:' poweroff --force --force"
                        )
                        failed_child.expect("AURA_KERNEL_UPDATE_POWEROFF_PASSWORD:", timeout=30)
                        failed_child.sendline(PASSWORD)
                        failed_child.expect(pexpect.EOF, timeout=120)
                        failed_child.close()
                        if failed_child.exitstatus not in (0, None):
                            raise RuntimeError(
                                f"{args.arch} QEMU did not power off after automatic rollback; "
                                f"see {failed_log}"
                            )
                    else:
                        raise RuntimeError(
                            f"{args.arch} deliberately broken candidate did not fail "
                            f"through the expected root-UUID path or recover to login "
                            f"(result {failed_result}); see {failed_log}"
                        )
                except Exception:
                    if failed_child.logfile:
                        failed_child.logfile.flush()
                    failed_child.close(force=True)
                    report_serial_log_tail(failed_log)
                    raise
                finally:
                    if failed_child.logfile:
                        failed_child.logfile.close()

            fallback_log = log_dir / f"aura-{args.arch}-apt-kernel-rollback-fallback.log"
            fallback_child = spawn_qemu(
                args.arch,
                disk,
                vars_template,
                iso=None,
                log_path=fallback_log,
                timeout=480,
                secure_boot=args.secure_boot,
            )
            try:
                login(fallback_child)
                verify_script = f"""set -eu
candidate={shlex.quote(candidate_release)}
old="$(cat /var/lib/aura-kernel/known-good)"
test -n "$old" && test "$old" != "$candidate"
test "$(uname -r)" = "$old"
test ! -e /var/lib/aura-kernel/pending
test -s "/boot/vmlinuz-aura-$candidate"
dpkg-query -W "aura-kernel-image-$candidate" >/dev/null
test "$(dpkg-query -W -f='${{Version}}' aura-kernel)" = {shlex.quote(candidate_package_version)}
if [ "{int(args.secure_boot)}" = 1 ]; then
  test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
  cmp -s /boot/vmlinuz-aura-current "/boot/vmlinuz-aura-$old"
  cmp -s /boot/vmlinuz-aura-current.sig "/boot/vmlinuz-aura-$old.sig"
  cmp -s /boot/aura-initramfs-current.cpio.gz "/boot/aura-initramfs-$old.cpio.gz"
  cmp -s /boot/aura-initramfs-current.cpio.gz.sig "/boot/aura-initramfs-$old.cpio.gz.sig"
  gpgv --keyring /usr/share/aura-kernel/secureboot/grub-trusted-key.gpg /boot/vmlinuz-aura-current.sig /boot/vmlinuz-aura-current >/dev/null
  gpgv --keyring /usr/share/aura-kernel/secureboot/grub-trusted-key.gpg /boot/aura-initramfs-current.cpio.gz.sig /boot/aura-initramfs-current.cpio.gz >/dev/null
else
  rollback_candidate="$candidate-rollback-test"
  test "$(cat /usr/share/aura-kernel/current-version)" = "$rollback_candidate"
  test -s "/boot/vmlinuz-aura-$rollback_candidate"
  cmp -s "/boot/vmlinuz-aura-$rollback_candidate" "/boot/vmlinuz-aura-$candidate"
  grub_state="$(grub-editenv /boot/grub/grubenv list)"
  printf '%s\\n' "$grub_state" | grep -Fx "saved_entry=aura-$old" >/dev/null
  if printf '%s\\n' "$grub_state" | grep -q '^next_entry='; then
    echo "GRUB did not consume the failed one-shot candidate entry" >&2
    exit 1
  fi
  rm -f "/boot/vmlinuz-aura-$rollback_candidate" \\
    "/boot/aura-initramfs-$rollback_candidate.cpio.gz" \\
    "/usr/share/aura-kernel/$rollback_candidate.conf"
  printf '%s\\n' "$candidate" > /usr/share/aura-kernel/current-version
  /usr/lib/aura-kernel/update-grub-menu
  test "$(cat /usr/share/aura-kernel/current-version)" = "$candidate"
fi
echo "AURA_KERNEL_APT_ROLLBACK_CONFIRMED running=$(uname -r) known_good=$old candidate=$candidate"
"""
                run_sudo_script(
                    fallback_child,
                    verify_script,
                    "AURA_KERNEL_APT_ROLLBACK_CONFIRMED",
                    timeout=120,
                )
                fallback_child.sendline(
                    "sudo -S -p 'AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:' poweroff --force --force"
                )
                fallback_child.expect("AURA_KERNEL_UPDATE_POWER_OFF_PASSWORD:", timeout=30)
                fallback_child.sendline(PASSWORD)
                fallback_child.expect(pexpect.EOF, timeout=120)
                fallback_child.close()
                if fallback_child.exitstatus not in (0, None):
                    raise RuntimeError(
                        f"{args.arch} fallback QEMU did not shut down after rollback confirmation; "
                        f"see {fallback_log}"
                    )
            except Exception:
                if fallback_child.logfile:
                    fallback_child.logfile.flush()
                fallback_child.close(force=True)
                report_serial_log_tail(fallback_log)
                raise
            finally:
                if fallback_child.logfile:
                    fallback_child.logfile.close()

            print(
                f"Aura {args.arch}: signed APT candidate {candidate_release} was not promoted; "
                "the previously confirmed kernel booted and recovery state was checked."
            )
            return 0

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
