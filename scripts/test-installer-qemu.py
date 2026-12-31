#!/usr/bin/env python3
"""Install Aura OS to a disposable QEMU disk, then boot the installed disk."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pexpect


ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "build" / "qemu-installer"


def require_file(path: Path, description: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"required {description} is missing or empty: {path}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def report_serial_log_tail(log_path: Path, *, max_lines: int = 160) -> None:
    """Print the guest serial failure context into the GitHub Actions job log."""
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        print(f"Could not read serial log {log_path}: {exc}", file=sys.stderr)
        return
    print(
        f"\n===== Last {min(max_lines, len(lines))} lines of {log_path} =====",
        file=sys.stderr,
    )
    for line in lines[-max_lines:]:
        print(line, file=sys.stderr)
    print(f"===== End of {log_path} =====\n", file=sys.stderr)


def qemu_profile(
    architecture: str,
    disk: Path,
    firmware_vars: Path,
    *,
    iso: Path | None,
    backup_disk: Path | None = None,
    efi_disk: Path | None = None,
    secure_boot: bool = False,
    monitor_socket: Path | None = None,
) -> tuple[str, list[str]]:
    target_boot_index = "2" if iso is not None else "1"
    monitor_args = (
        ["-monitor", f"unix:{monitor_socket},server=on,wait=off"]
        if monitor_socket is not None
        else ["-monitor", "none"]
    )
    common = [
        "-m",
        "2048",
        "-smp",
        "2",
        "-display",
        "none",
        "-serial",
        "stdio",
        *monitor_args,
        "-no-reboot",
        "-drive",
        f"if=pflash,format=raw,unit=1,file={firmware_vars}",
    ]

    if architecture == "x86_64":
        binary = "qemu-system-x86_64"
        if secure_boot:
            code_value = os.environ.get("AURA_QEMU_SECURE_BOOT_CODE_FILE", "")
            if not code_value:
                raise RuntimeError("QEMU Secure Boot firmware code was not prepared")
            code = Path(code_value)
            machine = "q35,smm=on,accel=tcg"
        else:
            code = Path(os.environ.get("OVMF_CODE", "/usr/share/OVMF/OVMF_CODE_4M.fd"))
            machine = "q35,accel=tcg"
        args = [
            "-machine",
            machine,
            "-cpu",
            "qemu64",
            "-drive",
            f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
            "-drive",
            f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device",
            f"virtio-blk-pci,drive=target,bootindex={target_boot_index}",
            *(["-drive", f"if=none,id=efi,format=raw,file={efi_disk},cache=none", "-device", "virtio-blk-pci,drive=efi"] if efi_disk is not None else []),
            *(["-drive", f"if=none,id=backup,format=raw,file={backup_disk},cache=none", "-device", "virtio-blk-pci,drive=backup"] if backup_disk is not None else []),
            "-netdev",
            "user,id=auranet,ipv4=on,ipv6=on,net=10.0.2.0/24,host=10.0.2.2,dhcpstart=10.0.2.15,dns=10.0.2.3",
            "-device",
            "virtio-net-pci,netdev=auranet",
        ]
        if iso is not None:
            args += [
                "-device",
                "ich9-ahci,id=ahci",
                "-drive",
                f"if=none,id=cdrom,media=cdrom,readonly=on,format=raw,file={iso}",
                "-device",
                "ide-cd,drive=cdrom,bus=ahci.1,bootindex=1",
                "-boot",
                "order=d",
            ]
        else:
            args += ["-boot", "order=c"]
        if secure_boot:
            args += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
        return binary, args + common

    if architecture == "aarch64":
        binary = "qemu-system-aarch64"
        if secure_boot:
            code_value = os.environ.get("AURA_QEMU_SECURE_BOOT_CODE_FILE", "")
            if not code_value:
                raise RuntimeError("QEMU Secure Boot firmware code was not prepared")
            code = Path(code_value)
        else:
            code = Path(os.environ.get("AAVMF_CODE", "/usr/share/AAVMF/AAVMF_CODE.fd"))
        args = [
            "-machine",
            "virt,gic-version=3,accel=tcg",
            "-cpu",
            "cortex-a57",
            "-drive",
            f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
            "-drive",
            f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device",
            f"virtio-blk-device,drive=target,bootindex={target_boot_index}",
            *(["-drive", f"if=none,id=efi,format=raw,file={efi_disk},cache=none", "-device", "virtio-blk-device,drive=efi"] if efi_disk is not None else []),
            *(["-drive", f"if=none,id=backup,format=raw,file={backup_disk},cache=none", "-device", "virtio-blk-device,drive=backup"] if backup_disk is not None else []),
            "-netdev",
            "user,id=auranet,ipv4=on,ipv6=on,net=10.0.2.0/24,host=10.0.2.2,dhcpstart=10.0.2.15,dns=10.0.2.3",
            "-device",
            "virtio-net-device,netdev=auranet",
        ]
        if monitor_socket is not None:
            # The AArch64 virt machine has no implicit PS/2 keyboard. Provide
            # a firmware-visible USB keyboard so QEMU monitor sendkey events
            # can select the signed GRUB fallback entry.
            args += [
                "-device",
                "qemu-xhci,id=usb",
                "-device",
                "usb-kbd,bus=usb.0",
            ]
        if iso is not None:
            args += [
                "-device",
                "virtio-scsi-device,id=scsi0",
                "-drive",
                f"if=none,id=cdrom,media=cdrom,readonly=on,format=raw,file={iso}",
                "-device",
                "scsi-cd,drive=cdrom,bus=scsi0.0,bootindex=1",
                "-boot",
                "order=d",
            ]
        else:
            args += ["-boot", "order=c"]
        return binary, args + common

    if architecture == "riscv64":
        binary = "qemu-system-riscv64"
        code = Path(
            os.environ.get(
                "RISCV_EFI_CODE", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_CODE.fd"
            )
        )
        vars_template = os.environ.get(
            "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
        )
        # RISC-V firmware uses blockdev nodes rather than the x86 pflash syntax.
        common = [
            "-m",
            "2048",
            "-smp",
            "2",
            "-display",
            "none",
            "-serial",
            "stdio",
            "-monitor",
            "none",
            "-no-reboot",
            "-blockdev",
            f"node-name=pflash0,driver=file,read-only=on,filename={code}",
            "-blockdev",
            f"node-name=pflash1,driver=file,filename={firmware_vars}",
            "-drive",
            f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device",
            f"virtio-blk-device,drive=target,bootindex={target_boot_index}",
            "-netdev",
            "user,id=auranet,ipv4=on,ipv6=on,net=10.0.2.0/24,host=10.0.2.2,dhcpstart=10.0.2.15,dns=10.0.2.3",
            "-device",
            "virtio-net-device,netdev=auranet",
            *(["-drive", f"if=none,id=efi,format=raw,file={efi_disk},cache=none", "-device", "virtio-blk-device,drive=efi"] if efi_disk is not None else []),
            *(["-drive", f"if=none,id=backup,format=raw,file={backup_disk},cache=none", "-device", "virtio-blk-device,drive=backup"] if backup_disk is not None else []),
            "-machine",
            "virt,pflash0=pflash0,pflash1=pflash1,acpi=off,accel=tcg",
            "-cpu",
            "rv64",
        ]
        if iso is not None:
            common += [
                "-device",
                "virtio-scsi-device,id=scsi0",
                "-drive",
                f"if=none,id=cdrom,media=cdrom,readonly=on,format=raw,file={iso}",
                "-device",
                "scsi-cd,drive=cdrom,bus=scsi0.0,bootindex=1",
                "-boot",
                "order=d",
            ]
        else:
            common += ["-boot", "order=c"]
        return binary, common

    raise ValueError(f"unsupported architecture: {architecture}")


def spawn_qemu(
    architecture: str,
    disk: Path,
    vars_template: Path,
    *,
    iso: Path | None,
    log_path: Path,
    timeout: int,
    backup_disk: Path | None = None,
    efi_disk: Path | None = None,
    secure_boot: bool = False,
    monitor_socket: Path | None = None,
) -> pexpect.spawn:
    firmware_vars = LOG_DIR / f"{architecture}-{ 'installer' if iso else 'installed' }-vars.fd"
    shutil.copyfile(vars_template, firmware_vars)
    binary, args = qemu_profile(
        architecture, disk, firmware_vars, iso=iso, backup_disk=backup_disk,
        efi_disk=efi_disk, secure_boot=secure_boot, monitor_socket=monitor_socket,
    )
    if shutil.which(binary) is None:
        raise RuntimeError(f"QEMU binary is not installed: {binary}")
    child = pexpect.spawn(
        binary,
        args=args,
        cwd=str(ROOT),
        encoding="utf-8",
        codec_errors="replace",
        timeout=timeout,
        env=os.environ.copy(),
    )
    # Keep guest output for diagnostics, but never persist host-to-guest input.
    # pexpect.logfile records both directions and would expose CI login/sudo passwords.
    child.logfile_read = log_path.open("w", encoding="utf-8")
    return child


def run_offline_rescue(architecture: str, iso: Path, disk: Path, efi_disk: Path, backup_disk: Path) -> None:
    """Boot the installer ISO's inspection-only rescue mode and prove the disk is untouched."""
    if architecture == "x86_64":
        vars_template = Path(
            os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
        )
    elif architecture == "aarch64":
        vars_template = Path(
            os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd")
        )
    else:
        vars_template = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    require_file(vars_template, "UEFI variables template")

    before_digest = sha256_file(disk)
    backup_before_digest = sha256_file(backup_disk)
    efi_before_digest = sha256_file(efi_disk)
    log_path = LOG_DIR / f"aura-{architecture}-offline-rescue.log"
    child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=iso,
        log_path=log_path,
        timeout=300,
        backup_disk=backup_disk,
        efi_disk=efi_disk,
    )
    try:
        child.expect("Choose boot mode", timeout=240)
        child.sendline("r")
        child.expect("AURA_RESCUE_ROOT_RO_OK", timeout=60)
        child.expect("AURA_RESCUE_ESP_RO_OK", timeout=60)
        child.expect("AURA_RESCUE_READY", timeout=180)
        child.expect("AURA_RECOVERY_CENTER_READY", timeout=30)
        child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
        child.sendline("7")
        # Keep the console marker short; discover the report inside the guest later.
        child.expect_exact("AURA_HARDWARE_REPORT_READY", timeout=30)

        child.expect("Press Enter to return to Recovery Center:", timeout=30)
        child.sendline("")
        child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
        child.sendline("5")
        child.expect("Select the root filesystem number to inspect:", timeout=30)
        child.sendline("1")
        child.expect("AURA_RESCUE_DIAGNOSTICS_COMPLETE", timeout=120)
        child.expect("Press Enter to return to Recovery Center:", timeout=30)
        child.sendline("")
        child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
        child.sendline("2")
        child.expect("Select the source root number:", timeout=30)
        child.sendline("1")
        child.expect("Select the backup destination number:", timeout=30)
        child.sendline("1")
        child.expect(r"Type BACKUP TO (/dev/[A-Za-z0-9]+) to confirm:", timeout=30)
        backup_target = child.match.group(1)
        child.sendline(f"BACKUP TO {backup_target}")
        child.expect("Final confirmation: type CREATE BACKUP to write the backup:", timeout=30)
        child.sendline("CREATE BACKUP")
        child.expect("AURA_BACKUP_COMPLETE", timeout=300)
        child.expect("Press Enter to return to Recovery Center:", timeout=60)
        child.sendline("")
        child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
        child.sendline("6")
        child.expect(r"\[Aura offline rescue\]# ", timeout=60)
        child.sendline(
            "findmnt -n -o OPTIONS --target /mnt/aura-rescue/root-1 "
            "| grep -Eq '(^|,)ro(,|$)' && echo AURA_RESCUE_READ_ONLY_OK"
        )
        child.expect("AURA_RESCUE_READ_ONLY_OK", timeout=30)
        child.sendline(
            "findmnt -n -o OPTIONS --target /mnt/aura-rescue/esp-1 "
            "| grep -Eq '(^|,)ro(,|$)' && echo AURA_RESCUE_ESP_READ_ONLY_OK"
        )
        child.expect("AURA_RESCUE_ESP_READ_ONLY_OK", timeout=30)
        child.sendline(
            "test -s /run/aura-rescue-report.tar.gz "
            "&& test -s /run/aura-rescue-report.tar.gz.sha256 "
            "&& (cd /run && sha256sum --check --status aura-rescue-report.tar.gz.sha256) "
            "&& tar -xOf /run/aura-rescue-report.tar.gz ./README.txt "
            "| grep -q 'Collection mode: offline, read-only' "
            "&& tar -xOf /run/aura-rescue-report.tar.gz ./os-release.txt "
            "| grep -q 'Aura OS QEMU rescue test' "
            "&& echo AURA_RESCUE_DIAGNOSTICS_ARCHIVE_OK"
        )
        child.expect("AURA_RESCUE_DIAGNOSTICS_ARCHIVE_OK", timeout=30)
        hardware_report_check = (
            "set -eu; "
            # Discover the report under the verified tmpfs in the guest. Avoid
            # sending long paths through a serial console that may wrap them.
            "set -- /run/aura-hardware-*/hardware-report.txt; "
            'test "$#" -eq 1; '
            'report=$1; checksum="$report.sha256"; '
            'case "$report" in /run/aura-hardware-*/hardware-report.txt) ;; *) exit 1 ;; esac; '
            'test -s "$report" && test -s "$checksum" '
            '&& test "$(findmnt -n -o FSTYPE --mountpoint /run)" = tmpfs '
            '&& test "$(stat -c %a "$(dirname "$report")")" = 700 '
            '&& test "$(stat -c %a "$report")" = 600 '
            '&& test "$(stat -c %a "$checksum")" = 600 '
            '&& (cd "$(dirname "$report")" '
            '&& sha256sum --check --status "$(basename "$checksum")") '
            '&& ! grep -Eiq '
            "'([[:xdigit:]]{8}-){4}[[:xdigit:]]{12}|([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}|([0-9]{1,3}[.]){3}[0-9]{1,3}|/(home|media|mnt)/' "
            '"$report" '
            "&& echo AURA_HARDWARE_REPORT_VALIDATED"
        )
        child.sendline(hardware_report_check)
        child.expect("AURA_HARDWARE_REPORT_VALIDATED", timeout=30)
        child.sendline("poweroff --force --force")
        child.expect(pexpect.EOF, timeout=120)
        child.close()
        if child.exitstatus not in (0, None):
            raise RuntimeError(
                f"offline rescue QEMU exited with status {child.exitstatus}; see {log_path}"
            )
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        if "AURA_INSTALLER_READY" in log_text:
            raise RuntimeError("offline rescue mode unexpectedly entered the installer")
        if sha256_file(disk) != before_digest:
            raise RuntimeError("offline rescue mode modified the source disk image")
        if sha256_file(backup_disk) == backup_before_digest:
            raise RuntimeError("offline rescue backup destination was not modified")
        if sha256_file(efi_disk) != efi_before_digest:
            raise RuntimeError("offline rescue mode modified the EFI source disk image")
        backup_match = re.search(r"Backup directory: AuraOS-backups/([A-Za-z0-9-]+)", log_text)
        if backup_match is None:
            raise RuntimeError("backup wizard did not report its completed backup directory")
        backup_dir = backup_match.group(1)
        listing = subprocess.run(
            ["debugfs", "-R", f"ls /AuraOS-backups/{backup_dir}", str(backup_disk)],
            check=False, capture_output=True, text=True,
        )
        if (listing.returncode != 0 or "manifest.txt" not in listing.stdout
                or "aura-rootfs-" not in listing.stdout or "aura-efi-" not in listing.stdout):
            raise RuntimeError("backup destination is missing its root archive or manifest")
        manifest = subprocess.run(
            ["debugfs", "-R", f"cat /AuraOS-backups/{backup_dir}/manifest.txt", str(backup_disk)],
            check=False, capture_output=True, text=True,
        )
        if (manifest.returncode != 0 or "source_mount=read-only" not in manifest.stdout
                or "efi_archive=aura-efi-" not in manifest.stdout or "repair_performed=no" not in manifest.stdout):
            raise RuntimeError("backup manifest is missing its read-only safety metadata")

        archive_names = re.findall(r"(?m)^(root_archive|efi_archive)=([^\n]+)$", manifest.stdout)
        expected_archives = dict(archive_names)
        if expected_archives.get("root_archive") is None or expected_archives.get("efi_archive") is None:
            raise RuntimeError("backup manifest does not name both root and EFI archives")
        verification_dir = LOG_DIR / f"{architecture}-backup-verification"
        verification_dir.mkdir(parents=True, exist_ok=True)
        for archive_kind in ("root_archive", "efi_archive"):
            archive_name = expected_archives[archive_kind]
            if archive_name == "none":
                raise RuntimeError(f"backup manifest omitted the expected {archive_kind}")
            # Keep the archive basename unchanged because the embedded .sha256
            # file refers to that relative name.
            archive_path = verification_dir / archive_name
            checksum_path = verification_dir / f"{archive_name}.sha256"
            archive_in_image = f"/AuraOS-backups/{backup_dir}/{archive_name}"
            checksum_in_image = f"/AuraOS-backups/{backup_dir}/{archive_name}.sha256"
            for image_path, host_path in (
                (archive_in_image, archive_path),
                (checksum_in_image, checksum_path),
            ):
                extracted = subprocess.run(
                    ["debugfs", "-R", f"dump {image_path} {host_path}", str(backup_disk)],
                    check=False, capture_output=True, text=True,
                )
                if extracted.returncode != 0 or not host_path.is_file():
                    raise RuntimeError(f"could not extract backup artifact for verification: {image_path}")
            subprocess.run(["gzip", "-t", str(archive_path)], check=True)
            subprocess.run(["tar", "-tzf", str(archive_path)], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(
                ["sha256sum", "--check", "--status", checksum_path.name],
                check=True,
                cwd=verification_dir,
            )
        return backup_dir

    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        child.close(force=True)
        report_serial_log_tail(log_path)
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()

def run_offline_restore(
    architecture: str,
    iso: Path,
    disk: Path,
    efi_disk: Path,
    backup_disk: Path,
    *,
    verify_only: bool = False,
) -> None:
    """Verify a backup without writes, or restore damaged root/EFI test volumes."""
    if architecture == "x86_64":
        vars_template = Path(os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd"))
    elif architecture == "aarch64":
        vars_template = Path(os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd"))
    else:
        vars_template = Path(os.environ.get("RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"))
    require_file(vars_template, "UEFI variables template")

    backup_before_digest = sha256_file(backup_disk)
    root_before_digest = sha256_file(disk)
    efi_before_digest = sha256_file(efi_disk)
    suffix = "verify" if verify_only else "restore"
    log_path = LOG_DIR / f"aura-{architecture}-offline-{suffix}.log"
    child = spawn_qemu(
        architecture, disk, vars_template, iso=iso, log_path=log_path,
        timeout=360, backup_disk=backup_disk, efi_disk=efi_disk,
    )
    try:
        child.expect("Choose boot mode", timeout=240)
        child.sendline("r")
        child.expect("AURA_RESCUE_ROOT_RO_OK", timeout=60)
        child.expect("AURA_RESCUE_ESP_RO_OK", timeout=60)
        child.expect("AURA_RESCUE_READY", timeout=180)
        child.expect("AURA_RECOVERY_CENTER_READY", timeout=30)
        child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
        child.sendline("3" if verify_only else "4")

        child.expect("Select the target root number:", timeout=30)
        child.sendline("1")
        child.expect("Select the backup filesystem number:", timeout=30)
        child.sendline("1")
        child.expect("Select the backup number:", timeout=60)
        child.sendline("1")

        if verify_only:
            child.expect("AURA_BACKUP_VERIFY_COMPLETE", timeout=120)
            child.expect("Press Enter to return to Recovery Center:", timeout=60)
            child.sendline("")
            child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)

            # A wrong final confirmation must abort without writing to any disk.
            child.sendline("4")
            child.expect("Select the target root number:", timeout=30)
            child.sendline("1")
            child.expect("Select the backup filesystem number:", timeout=30)
            child.sendline("1")
            child.expect("Select the backup number:", timeout=60)
            child.sendline("1")
            child.expect(r"Type RESTORE TO (/dev/[A-Za-z0-9]+) to confirm:", timeout=60)
            target = child.match.group(1)
            child.sendline(f"RESTORE TO {target}")
            child.expect("Final confirmation: type RESTORE AURA to overwrite the selected installation:", timeout=30)
            child.sendline("CANCEL RESTORE")
            child.expect("final restore confirmation did not match", timeout=30)
            child.expect("Press Enter to return to Recovery Center:", timeout=60)
            child.sendline("")
            child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
            child.sendline("6")
            child.expect(r"\[Aura offline rescue\]# ", timeout=60)
            child.sendline("echo AURA_RESTORE_CANCELLED_OK")
            child.expect("AURA_RESTORE_CANCELLED_OK", timeout=30)
            child.sendline("poweroff --force --force")
            child.expect(pexpect.EOF, timeout=120)
            child.close()
            if child.exitstatus not in (0, None):
                raise RuntimeError(
                    f"offline backup verification QEMU exited with status {child.exitstatus}; see {log_path}"
                )
        else:
            child.expect(r"Type RESTORE TO (/dev/[A-Za-z0-9]+) to confirm:", timeout=60)
            target = child.match.group(1)
            child.sendline(f"RESTORE TO {target}")
            child.expect("Final confirmation: type RESTORE AURA to overwrite the selected installation:", timeout=30)
            child.sendline("RESTORE AURA")
            child.expect("AURA_RESTORE_COMPLETE", timeout=300)
            child.expect("Press Enter to return to Recovery Center:", timeout=60)
            child.sendline("")
            child.expect_exact("Select Recovery Center action [1-8]:", timeout=30)
            child.sendline("6")
            child.expect(r"\[Aura offline rescue\]# ", timeout=60)
            child.sendline(
                "findmnt -n -o OPTIONS --target /mnt/aura-rescue/root-1 "
                "| grep -Eq '(^|,)ro(,|$)' && echo AURA_RESTORE_ROOT_RO_OK"
            )
            child.expect("AURA_RESTORE_ROOT_RO_OK", timeout=30)
            child.sendline(
                "findmnt -n -o OPTIONS --target /mnt/aura-rescue/esp-1 "
                "| grep -Eq '(^|,)ro(,|$)' && echo AURA_RESTORE_EFI_RO_OK"
            )
            child.expect("AURA_RESTORE_EFI_RO_OK", timeout=30)
            child.sendline("poweroff --force --force")
            child.expect(pexpect.EOF, timeout=120)
            child.close()
            if child.exitstatus not in (0, None):
                raise RuntimeError(f"offline restore QEMU exited with status {child.exitstatus}; see {log_path}")
    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        child.close(force=True)
        report_serial_log_tail(log_path)
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()

    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    if "AURA_INSTALLER_READY" in log_text:
        raise RuntimeError("offline restore mode unexpectedly entered the installer")
    if sha256_file(backup_disk) != backup_before_digest:
        raise RuntimeError("offline restore modified the read-only backup disk image")

    if verify_only:
        if sha256_file(disk) != root_before_digest:
            raise RuntimeError("read-only backup verification modified the root disk image")
        if sha256_file(efi_disk) != efi_before_digest:
            raise RuntimeError("read-only backup verification modified the EFI disk image")
        if "AURA_BACKUP_VERIFY_COMPLETE" not in log_text:
            raise RuntimeError("offline backup verification did not reach its success marker")
        if "AURA_RESTORE_CANCELLED_OK" not in log_text:
            raise RuntimeError("restore was not cleanly cancelled after an incorrect final confirmation")
        if "AURA_RESTORE_COMPLETE" in log_text:
            raise RuntimeError("restore unexpectedly completed after an incorrect final confirmation")
        return

    root_marker = subprocess.run(
        ["debugfs", "-R", "cat /etc/aura-restore-sentinel", str(disk)],
        check=False, capture_output=True, text=True,
    )
    expected_root_marker = f"AURA-RESTORE-ROOT-{architecture}"
    if root_marker.returncode != 0 or expected_root_marker not in root_marker.stdout:
        raise RuntimeError("offline restore did not restore the original root sentinel")

    efi_loader = {
        "x86_64": "BOOTX64.EFI",
        "aarch64": "BOOTAA64.EFI",
        "riscv64": "BOOTRISCV64.EFI",
    }[architecture]
    efi_marker = subprocess.run(
        ["mtype", "-i", str(efi_disk), f"::/EFI/BOOT/{efi_loader}"],
        check=False, capture_output=True, text=True,
    )
    expected_efi_marker = f"AURA-RESTORE-EFI-{architecture}"
    if efi_marker.returncode != 0 or expected_efi_marker not in efi_marker.stdout:
        raise RuntimeError("offline restore did not restore the original EFI sentinel")

def run_installer(
    architecture: str, iso: Path, disk: Path, *, secure_boot: bool = False
) -> None:
    if architecture == "x86_64":
        vars_template = Path(
            os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
        )
    elif architecture == "aarch64":
        vars_template = Path(
            os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd")
        )
    else:
        vars_template = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    if secure_boot:
        vars_template = Path(os.environ.get("AURA_QEMU_SECURE_BOOT_VARS_FILE", ""))
    require_file(vars_template, "UEFI variables template")

    log_path = LOG_DIR / f"aura-{architecture}-installer.log"
    child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=iso,
        log_path=log_path,
        timeout=600,
        secure_boot=secure_boot,
    )
    try:
        child.expect("Choose boot mode")
        child.sendline("i")
        child.expect("AURA_INSTALLER_READY")
        child.expect("Choose installer interface")
        child.sendline("t")
        child.expect("Select the target disk number:")
        child.sendline("1")
        child.expect(r"Type ERASE (/dev/[A-Za-z0-9]+) to confirm:")
        target = child.match.group(1)
        child.sendline(f"ERASE {target}")
        child.expect("Final confirmation: type INSTALL AURA to begin writing:")
        child.sendline("INSTALL AURA")
        installer_result = child.expect(
            [
                "AURA_INSTALL_COMPLETE",
                "Installer stopped with an error",
                "ERROR:",
                r"(?m)^# ",
                pexpect.EOF,
            ],
            timeout=600,
        )
        if installer_result != 0:
            reasons = (
                "installer returned to the rescue shell",
                "installer reported an explicit error",
                "installer returned to the rescue shell prompt",
                "installer process exited before the success marker",
            )
            raise RuntimeError(
                f"{architecture} installer did not complete: "
                f"{reasons[installer_result - 1]}; see {log_path}"
            )
        child.sendline("")
        child.expect(pexpect.EOF, timeout=120)
        child.close()
        if child.exitstatus not in (0, None):
            raise RuntimeError(
                f"installer QEMU exited with status {child.exitstatus}; see {log_path}"
            )
    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        child.close(force=True)
        report_serial_log_tail(log_path)
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()


def run_installed_boot(
    architecture: str, disk: Path, *, secure_boot: bool = False
) -> None:
    if architecture == "x86_64":
        vars_template = Path(
            os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
        )
    elif architecture == "aarch64":
        vars_template = Path(
            os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd")
        )
    else:
        vars_template = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    if secure_boot:
        vars_template = Path(os.environ.get("AURA_QEMU_SECURE_BOOT_VARS_FILE", ""))
    require_file(vars_template, "UEFI variables template")

    log_path = LOG_DIR / f"aura-{architecture}-installed-boot.log"
    child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=None,
        log_path=log_path,
        timeout=480,
        secure_boot=secure_boot,
    )
    password = "Aura-CI-Only-2026!"
    username = "auraci"
    initramfs_mode = "embedded-in-kernel" if architecture == "riscv64" else "external"
    grub_initrd_check = (
        "! grep -Eq \"^[[:space:]]*initrd[[:space:]]\" /boot/grub/grub.cfg"
        if architecture == "riscv64"
        else (
            "if [ -f /etc/aura-kernel/secureboot ]; then "
            "test -s /boot/aura-initramfs-current.cpio.gz "
            "&& test -s /boot/aura-initramfs-current.cpio.gz.sig "
            "&& test -s /boot/aura-initramfs-fallback.cpio.gz "
            "&& test -s /boot/aura-initramfs-fallback.cpio.gz.sig "
            "&& test -s /usr/share/aura-kernel/trust/grub-trusted-key.gpg; "
            "else grep -Eq \"^[[:space:]]*initrd[[:space:]]+/boot/aura-initramfs-[^ ]+\\.cpio\\.gz$\" /boot/grub/grub.cfg; fi"
        )
    )

    secure_boot_check = (
        '&& { mountpoint -q /sys/firmware/efi/efivars || '
        'mount -t efivarfs efivarfs /sys/firmware/efi/efivars; } '
        '&& secure_boot_var=$(find /sys/firmware/efi/efivars -maxdepth 1 '
        '-type f -name "SecureBoot-*" -print -quit) '
        '&& test -n "$secure_boot_var" '
        '&& secure_boot_state=$(od -An -j4 -N1 -tu1 "$secure_boot_var" | tr -d " ") '
        '&& test "$secure_boot_state" = 1 '
        '&& echo AURA_UEFI_SECURE_BOOT_ENABLED '
        if secure_boot else ""
    )

    try:
        root_boot_result = child.expect(
            [
                "AURA_ROOT_DEVICE_MATCHED",
                "Kernel panic",
                "ERROR:",
                pexpect.EOF,
            ],
            timeout=360,
        )
        if root_boot_result != 0:
            reasons = (
                "installed kernel panicked before the persistent-root init completed",
                "persistent-root initramfs reported an explicit error",
                "installed kernel exited before root UUID discovery",
            )
            raise RuntimeError(
                f"{architecture} installed disk did not reach persistent-root init: "
                f"{reasons[root_boot_result - 1]}; see {log_path}"
            )
        child.expect("New username")
        child.sendline(username)
        child.expect("New password:")
        child.sendline(password)
        child.expect("Retype new password:")
        child.sendline(password)
        child.expect("initial administrator account is ready")
        child.expect("login:")
        child.sendline(username)
        child.expect("Password:")
        child.sendline(password)
        child.expect(r"[$#] ")
        command = (
            "id -nG | tr ' ' '\\n' | grep -qx sudo && echo AURA_SUDO_GROUP_OK; "
            "systemctl is-active systemd-networkd.service; "
            "systemctl is-active systemd-resolved.service; "
            "network_ok=0; "
            "for attempt in $(seq 1 60); do "
            "if ip -4 -o addr show scope global | grep -q 'inet 10\\.0\\.2\\.' "
            "&& ip -4 route show default | grep -q '^default ' "
            "&& getent ahostsv4 deb.debian.org >/dev/null 2>&1; then "
            "network_ok=1; break; fi; sleep 2; done; "
            "test \"$network_ok\" -eq 1 && echo AURA_NETWORK_OK; "
            "sudo -S sh -c 'test -s /var/lib/aura/firstboot/complete "
            "&& passwd -S root | grep -q \"^root L \" "
            "&& root_uuid=$(findmnt -n -o UUID /) "
            "&& grep -Fxq \"UUID=$root_uuid / ext4 defaults,noatime,errors=remount-ro 0 1\" /etc/fstab "
            "&& grep -Fxq \"root_uuid=$root_uuid\" /var/lib/aura/install-manifest "
            "&& esp_uuid=$(findmnt -n -o UUID /boot/efi) "
            "&& grep -Fxq \"UUID=$esp_uuid /boot/efi vfat umask=0077 0 2\" /etc/fstab "
            "&& loader=$(sed -n 's/^efi_loader=//p' /var/lib/aura/install-manifest) "
            "&& test -s \"/boot/efi/$loader\" "
            "&& { if [ -f /etc/aura-kernel/secureboot ]; then "
            "test -s /boot/vmlinuz-aura-current.sig "
            "&& test -s /boot/vmlinuz-aura-fallback.sig; "
            "else grep -Fq \"Recovery Mode)\" /boot/grub/grub.cfg; fi; } "
            f'&& grep -Fxq "initramfs_mode={initramfs_mode}" /var/lib/aura/install-manifest '
            f"&& {grub_initrd_check} "
            f"{secure_boot_check}"
            "&& current_kernel_version=$(cat /usr/share/aura-kernel/current-version) "
            "&& dpkg-query -W aura-kernel >/dev/null "
            "&& dpkg-query -W aura-kernel-image-$current_kernel_version >/dev/null "
            "&& test -s /boot/vmlinuz-aura-$current_kernel_version "
            "&& grep -Fxq \"$current_kernel_version\" /var/lib/aura-kernel/known-good "
            "&& test ! -e /var/lib/aura-kernel/pending "
            "&& { if grep -Fxq 'AURA_KERNEL_MODULES=1' /usr/share/aura-kernel/$current_kernel_version.conf; then test -s /lib/modules/$current_kernel_version/modules.dep; fi; } "
            "&& echo AURA_ROOT_UUID_FSTAB_ESP_OK "
            "&& cat /var/lib/aura/install-manifest "
            "&& cat /etc/fstab "
            "&& echo AURA_USER_LOGIN_OK'"
        )
        child.sendline(command)
        child.expect("AURA_SUDO_GROUP_OK")
        group_output = child.before + child.after
        child.expect("AURA_NETWORK_OK")
        network_output = child.before + child.after
        child.expect(r"password for auraci:")
        sudo_prompt_output = child.before
        child.sendline(password)
        if secure_boot:
            child.expect("AURA_UEFI_SECURE_BOOT_ENABLED", timeout=60)
        child.expect("AURA_ROOT_UUID_FSTAB_ESP_OK")
        child.expect("AURA_USER_LOGIN_OK")
        command_output = group_output + network_output + sudo_prompt_output + child.before + child.after
        if command_output.count("active") < 2:
            raise RuntimeError("networkd/resolved services did not both become active")
        child.sendline("sudo systemctl poweroff")
        child.expect(pexpect.EOF, timeout=120)
        child.close()
        if child.exitstatus not in (0, None):
            raise RuntimeError(
                f"installed-system QEMU exited with status {child.exitstatus}; see {log_path}"
            )
    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        child.close(force=True)
        report_serial_log_tail(log_path)
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()




def run_failed_kernel_candidate_rollback(architecture: str, disk: Path) -> None:
    """Prove a failed one-shot kernel candidate falls back to the known-good image."""
    if architecture == "x86_64":
        vars_template = Path(
            os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
        )
    elif architecture == "aarch64":
        vars_template = Path(
            os.environ.get("AAVMF_VARS", "/usr/share/AAVMF/AAVMF_VARS.fd")
        )
    else:
        vars_template = Path(
            os.environ.get(
                "RISCV_EFI_VARS", "/usr/share/qemu-efi-riscv64/RISCV_VIRT_VARS.fd"
            )
        )
    require_file(vars_template, "UEFI variables template")

    username = "auraci"
    password = "Aura-CI-Only-2026!"
    stage_log = LOG_DIR / f"aura-{architecture}-kernel-rollback-stage.log"
    child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=None,
        log_path=stage_log,
        timeout=480,
    )
    try:
        child.expect("AURA_ROOT_DEVICE_MATCHED", timeout=360)
        child.expect("login:", timeout=120)
        child.sendline(username)
        child.expect("Password:", timeout=60)
        child.sendline(password)
        child.expect(r"[$#] ", timeout=90)

        stage_script = r"""set -eu
previous="$(cat /usr/share/aura-kernel/current-version)"
test -n "$previous"
test "$(cat /var/lib/aura-kernel/known-good)" = "$previous"
test "$(uname -r)" = "$previous"
candidate="$previous-rollback-test"
config="/usr/share/aura-kernel/$previous.conf"
test -s "$config"
arch="$(sed -n 's/^AURA_KERNEL_ARCH=//p' "$config")"
mode="$(sed -n 's/^AURA_INITRAMFS_MODE=//p' "$config")"
modules="$(sed -n 's/^AURA_KERNEL_MODULES=//p' "$config")"
test -n "$arch" && test -n "$mode" && test -n "$modules"
cp "/boot/vmlinuz-aura-$previous" "/boot/vmlinuz-aura-$candidate"
if test "$mode" = external; then
  cp "/boot/aura-initramfs-$previous.cpio.gz" "/boot/aura-initramfs-$candidate.cpio.gz"
fi
printf 'AURA_KERNEL_ARCH=%s\nAURA_INITRAMFS_MODE=%s\nAURA_KERNEL_MODULES=%s\n' \
  "$arch" "$mode" "$modules" > "/usr/share/aura-kernel/$candidate.conf"
printf '%s\n' "$candidate" > /usr/share/aura-kernel/current-version
/usr/lib/aura-kernel/activate-kernel
root_uuid="$(findmnt -n -o UUID /)"
bad_uuid="00000000-0000-4000-8000-000000000000"
test "$root_uuid" != "$bad_uuid"
sed -i "/menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {/,/^}/ s/root=UUID=$root_uuid/root=UUID=$bad_uuid/" /boot/grub/grub.cfg
grep -A 6 -F "menuentry 'Aura OS ($candidate)' --id 'aura-$candidate' {" /boot/grub/grub.cfg \
  | grep -F "root=UUID=$bad_uuid" >/dev/null
grub_state="$(grub-editenv /boot/grub/grubenv list)"
printf '%s\n' "$grub_state" | grep -Fx "saved_entry=aura-$previous" >/dev/null
printf '%s\n' "$grub_state" | grep -Fx "next_entry=aura-$candidate" >/dev/null
printf 'AURA_ROLLBACK_PREVIOUS=%s\nAURA_ROLLBACK_CANDIDATE=%s\n' "$previous" "$candidate"
echo AURA_KERNEL_ROLLBACK_CANDIDATE_STAGED
"""
        child.sendline(
            "sudo -S -p 'AURA_ROLLBACK_STAGE_SUDO_PASSWORD:' sh -eu -c "
            + shlex.quote(stage_script)
        )
        child.expect("AURA_ROLLBACK_STAGE_SUDO_PASSWORD:", timeout=30)
        child.sendline(password)
        child.expect("AURA_KERNEL_ROLLBACK_CANDIDATE_STAGED", timeout=90)
        child.expect(r"[$#] ", timeout=30)
        child.sendline(
            "sudo -S -p 'AURA_ROLLBACK_REBOOT_PASSWORD:' systemctl reboot"
        )
        child.expect("AURA_ROLLBACK_REBOOT_PASSWORD:", timeout=30)
        child.sendline(password)
        child.expect(pexpect.EOF, timeout=120)
        child.close()
        if child.exitstatus not in (0, None):
            raise RuntimeError(
                f"{architecture} QEMU did not power-cycle into the staged kernel candidate; "
                f"see {stage_log}"
            )
    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        child.close(force=True)
        report_serial_log_tail(stage_log)
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()

    failed_log = LOG_DIR / f"aura-{architecture}-kernel-rollback-failed-candidate.log"
    failed_child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=None,
        log_path=failed_log,
        timeout=240,
    )
    try:
        failed_result = failed_child.expect(
            [
                "ERROR: no ext4 block device matched root=UUID after 10 seconds",
                "AURA_ROOT_DEVICE_MATCHED",
                "Kernel panic",
                pexpect.EOF,
            ],
            timeout=220,
        )
        if failed_result != 0:
            raise RuntimeError(
                f"{architecture} deliberately broken kernel candidate did not fail "
                f"through the expected root-UUID path (result {failed_result}); "
                f"see {failed_log}"
            )
        failed_child.close(force=True)
    except Exception:
        if failed_child.logfile_read:
            failed_child.logfile_read.flush()
        failed_child.close(force=True)
        report_serial_log_tail(failed_log)
        raise
    finally:
        if failed_child.logfile_read:
            failed_child.logfile_read.close()

    fallback_log = LOG_DIR / f"aura-{architecture}-kernel-rollback-fallback.log"
    fallback_child = spawn_qemu(
        architecture,
        disk,
        vars_template,
        iso=None,
        log_path=fallback_log,
        timeout=480,
    )
    try:
        fallback_child.expect("AURA_ROOT_DEVICE_MATCHED", timeout=360)
        fallback_child.expect("login:", timeout=120)
        fallback_child.sendline(username)
        fallback_child.expect("Password:", timeout=60)
        fallback_child.sendline(password)
        fallback_child.expect(r"[$#] ", timeout=90)
        cleanup_script = r"""set -eu
previous="$(cat /var/lib/aura-kernel/known-good)"
candidate="$(cat /var/lib/aura-kernel/pending)"
test -n "$previous" && test -n "$candidate"
test "$(uname -r)" = "$previous"
test "$candidate" = "$previous-rollback-test"
grub_state="$(grub-editenv /boot/grub/grubenv list)"
printf '%s\n' "$grub_state" | grep -Fx "saved_entry=aura-$previous" >/dev/null
if printf '%s\n' "$grub_state" | grep -q '^next_entry='; then
  echo "GRUB did not consume the one-shot failed candidate entry" >&2
  exit 1
fi
rm -f "/boot/vmlinuz-aura-$candidate" \
  "/boot/aura-initramfs-$candidate.cpio.gz" \
  "/usr/share/aura-kernel/$candidate.conf"
printf '%s\n' "$previous" > /usr/share/aura-kernel/current-version
rm -f /var/lib/aura-kernel/pending
grub-set-default "aura-$previous"
/usr/lib/aura-kernel/update-grub-menu
grub_state="$(grub-editenv /boot/grub/grubenv list)"
printf '%s\n' "$grub_state" | grep -Fx "saved_entry=aura-$previous" >/dev/null
if printf '%s\n' "$grub_state" | grep -q '^next_entry='; then
  echo "unexpected GRUB one-shot entry remained after rollback cleanup" >&2
  exit 1
fi
test ! -e "/boot/vmlinuz-aura-$candidate"
test ! -e /var/lib/aura-kernel/pending
echo AURA_KERNEL_ROLLBACK_CONFIRMED
"""
        fallback_child.sendline(
            "sudo -S -p 'AURA_ROLLBACK_VERIFY_SUDO_PASSWORD:' sh -eu -c "
            + shlex.quote(cleanup_script)
        )
        fallback_child.expect("AURA_ROLLBACK_VERIFY_SUDO_PASSWORD:", timeout=30)
        fallback_child.sendline(password)
        fallback_child.expect("AURA_KERNEL_ROLLBACK_CONFIRMED", timeout=90)
        fallback_child.expect(r"[$#] ", timeout=30)
        fallback_child.sendline("sudo systemctl poweroff")
        fallback_child.expect(pexpect.EOF, timeout=120)
        fallback_child.close()
        if fallback_child.exitstatus not in (0, None):
            raise RuntimeError(
                f"{architecture} fallback validation QEMU exited with status "
                f"{fallback_child.exitstatus}; see {fallback_log}"
            )
    except Exception:
        if fallback_child.logfile_read:
            fallback_child.logfile_read.flush()
        fallback_child.close(force=True)
        report_serial_log_tail(fallback_log)
        raise
    finally:
        if fallback_child.logfile_read:
            fallback_child.logfile_read.close()

    failed_text = failed_log.read_text(encoding="utf-8", errors="replace")
    fallback_text = fallback_log.read_text(encoding="utf-8", errors="replace")
    if "AURA_ROOT_UUID_REQUESTED" not in failed_text:
        raise RuntimeError("failed-candidate QEMU did not reach the initramfs root lookup")
    if "AURA_KERNEL_ROLLBACK_CONFIRMED" not in fallback_text:
        raise RuntimeError("known-good kernel fallback was not confirmed")
    print(
        f"{architecture}: failed candidate was rejected and the next boot returned "
        "to the previously confirmed kernel."
    )

def installed_root_uuid(architecture: str) -> str:
    log_path = LOG_DIR / f"aura-{architecture}-installed-boot.log"
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError(f"could not read the installed boot log: {exc}") from exc
    match = re.search(
        r"(?m)^root_uuid=([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$",
        log_text,
    )
    if match is None:
        raise RuntimeError("installed boot log did not expose a valid root_uuid manifest field")
    return match.group(1).lower()


def recovery_qemu_profile(
    architecture: str, disk: Path, root_uuid: str
) -> tuple[str, list[str]]:
    if architecture == "x86_64":
        binary = "qemu-system-x86_64"
        kernel = ROOT / "build/kernel-installed/x86_64/vmlinuz-x86_64"
        initramfs = ROOT / "build/initramfs/aura-initramfs-x86_64.cpio.gz"
        command_line = (
            f"console=ttyS0,115200n8 rdinit=/init panic=-1 "
            f"aura.rootfs=1 root=UUID={root_uuid} systemd.unit=aura-recovery.target"
        )
        args = [
            "-machine", "q35,accel=tcg", "-cpu", "qemu64", "-m", "2048", "-smp", "2",
            "-kernel", str(kernel), "-initrd", str(initramfs), "-append", command_line,
            "-drive", f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device", "virtio-blk-pci,drive=target",
        ]
    elif architecture == "aarch64":
        binary = "qemu-system-aarch64"
        kernel = ROOT / "build/kernel-installed/aarch64/vmlinuz-aarch64"
        initramfs = ROOT / "build/initramfs/aura-initramfs-aarch64.cpio.gz"
        command_line = (
            f"console=ttyAMA0,115200 rdinit=/init panic=-1 "
            f"aura.rootfs=1 root=UUID={root_uuid} systemd.unit=aura-recovery.target"
        )
        args = [
            "-machine", "virt,accel=tcg", "-cpu", "cortex-a57", "-m", "2048", "-smp", "2",
            "-kernel", str(kernel), "-initrd", str(initramfs), "-append", command_line,
            "-drive", f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device", "virtio-blk-device,drive=target",
        ]
    elif architecture == "riscv64":
        binary = "qemu-system-riscv64"
        kernel = ROOT / "build/kernel-installed/riscv64/vmlinuz-riscv64"
        command_line = (
            f"console=ttyS0,115200 rdinit=/init panic=-1 "
            f"aura.rootfs=1 root=UUID={root_uuid} systemd.unit=aura-recovery.target"
        )
        args = [
            "-machine", "virt,accel=tcg", "-cpu", "rv64", "-m", "2048", "-smp", "2",
            "-bios", "default", "-kernel", str(kernel), "-append", command_line,
            "-drive", f"if=none,id=target,format=raw,file={disk},cache=none",
            "-device", "virtio-blk-device,drive=target",
        ]
    else:
        raise ValueError(f"unsupported architecture: {architecture}")

    require_file(kernel, "installed Recovery Mode kernel")
    if architecture != "riscv64":
        require_file(initramfs, "Recovery Mode initramfs")
    args += ["-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot"]
    return binary, args


def run_recovery_boot(architecture: str, disk: Path) -> None:
    root_uuid = installed_root_uuid(architecture)
    binary, args = recovery_qemu_profile(architecture, disk, root_uuid)
    if shutil.which(binary) is None:
        raise RuntimeError(f"QEMU binary is not installed: {binary}")

    username = "auraci"
    password = "Aura-CI-Only-2026!"
    log_path = LOG_DIR / f"aura-{architecture}-recovery-boot.log"
    child = pexpect.spawn(
        binary,
        args=args,
        cwd=str(ROOT),
        encoding="utf-8",
        codec_errors="replace",
        timeout=300,
        env=os.environ.copy(),
    )
    child.logfile = log_path.open("w", encoding="utf-8")
    try:
        child.expect("AURA_RECOVERY_MODE_READY", timeout=300)
        child.expect(re.compile(r"login:\s*", re.IGNORECASE), timeout=120)
        child.sendline(username)
        child.expect(re.compile(r"Password:\s*", re.IGNORECASE), timeout=60)
        child.sendline(password)
        child.expect(re.compile(r"[$#] "), timeout=90)
        child.sendline(
            "if systemctl is-active --quiet aura-recovery.target "
            "&& systemctl is-active --quiet systemd-user-sessions.service "
            "&& ! systemctl is-active --quiet multi-user.target "
            "&& ! systemctl is-active --quiet systemd-networkd.service "
            "&& ! systemctl is-active --quiet systemd-resolved.service "
            "&& ! systemctl is-active --quiet systemd-timesyncd.service; "
            "then echo AURA_RECOVERY_TARGET_OK; else echo AURA_RECOVERY_TARGET_FAIL; fi"
        )
        result = child.expect(
            ["AURA_RECOVERY_TARGET_OK", "AURA_RECOVERY_TARGET_FAIL"],
            timeout=60,
        )
        if result != 0:
            raise RuntimeError("Recovery Mode started the wrong target or normal network services")
        child.sendline("sudo -S -p 'AURA_RECOVERY_SUDO_PASSWORD:' systemctl poweroff")
        child.expect("AURA_RECOVERY_SUDO_PASSWORD:", timeout=30)
        child.sendline(password)
        child.expect(pexpect.EOF, timeout=120)
        child.close()
        if child.exitstatus not in (0, None):
            raise RuntimeError(
                f"Recovery Mode QEMU exited with status {child.exitstatus}; see {log_path}"
            )
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        if "New username" in log_text:
            raise RuntimeError("first-boot wizard unexpectedly ran after first-user setup was complete")
    except Exception:
        if child.logfile:
            child.logfile.flush()
        child.close(force=True)
        report_serial_log_tail(log_path)
        raise
    finally:
        if child.logfile:
            child.logfile.close()


def write_disk_metadata(architecture: str, disk: Path, iso: Path) -> Path:
    result = subprocess.run(
        ["sfdisk", "--dump", str(disk)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"could not inspect installed GPT image: {detail}")
    digest_state = hashlib.sha256()
    with iso.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest_state.update(chunk)
    digest = digest_state.hexdigest()
    report = LOG_DIR / f"aura-{architecture}-install-disk.sfdisk"
    report.write_text(
        f"architecture={architecture}\n"
        f"iso={iso.name}\n"
        f"iso_sha256={digest}\n"
        "sfdisk_partition_table:\n"
        f"{result.stdout}",
        encoding="utf-8",
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arch", required=True, choices=("x86_64", "aarch64", "riscv64"))
    parser.add_argument(
        "--iso",
        type=Path,
        default=ROOT / "build" / "iso" / f"aura-os-{os.environ.get('TARGET_ARCH', 'x86_64')}-uefi.iso",
    )
    parser.add_argument(
        "--disk",
        type=Path,
        default=LOG_DIR / f"aura-{os.environ.get('TARGET_ARCH', 'x86_64')}-target.raw",
    )
    parser.add_argument(
        "--secure-boot",
        action="store_true",
        help="enforce the enrolled Aura owner key in QEMU firmware for x86_64/AArch64",
    )
    args = parser.parse_args()
    if args.secure_boot and args.arch == "riscv64":
        parser.error("installed-system Secure Boot validation is not implemented for riscv64")
    if args.secure_boot:
        for variable in ("AURA_QEMU_SECURE_BOOT_CODE_FILE", "AURA_QEMU_SECURE_BOOT_VARS_FILE"):
            if not os.environ.get(variable):
                parser.error(f"{variable} must be prepared before --secure-boot")

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    iso = args.iso.resolve()
    disk = args.disk.resolve()
    require_file(iso, "installable ISO")
    if disk.exists():
        disk.unlink()
    efi_disk = LOG_DIR / f"aura-{args.arch}-efi.raw"
    if efi_disk.exists():
        efi_disk.unlink()
    subprocess.run(["truncate", "-s", "128M", str(efi_disk)], check=True)
    subprocess.run(["mkfs.vfat", "-F", "32", "-n", "AURA_EFI", str(efi_disk)], check=True, stdout=subprocess.DEVNULL)
    efi_uuid = subprocess.run(
        ["blkid", "-s", "UUID", "-o", "value", str(efi_disk)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    fstab_seed = LOG_DIR / f"aura-{args.arch}-rescue-fstab"

    backup_disk = LOG_DIR / f"aura-{args.arch}-backup.raw"
    if backup_disk.exists():
        backup_disk.unlink()
    subprocess.run(["truncate", "-s", "1G", str(backup_disk)], check=True)
    subprocess.run(["mkfs.ext4", "-F", "-L", "AURA_BACKUP", str(backup_disk)], check=True, stdout=subprocess.DEVNULL)

    subprocess.run(["truncate", "-s", "6G", str(disk)], check=True)
    subprocess.run(
        [
            "mkfs.ext4",
            "-F",
            "-L",
            "AURA_ROOTFS",
            "-E",
            "lazy_itable_init=1,lazy_journal_init=1",
            str(disk),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        ["debugfs", "-w", "-R", "mkdir /etc", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    root_uuid = subprocess.run(
        ["blkid", "-s", "UUID", "-o", "value", str(disk)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    fstab_seed.write_text(
        f"UUID={root_uuid} / ext4 defaults,noatime 0 1\n"
        f"UUID={efi_uuid} /boot/efi vfat umask=0077 0 2\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["debugfs", "-w", "-R", f"write {fstab_seed} /etc/fstab", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    root_sentinel = LOG_DIR / f"aura-{args.arch}-restore-root-sentinel"
    root_sentinel.write_text(f"AURA-RESTORE-ROOT-{args.arch}\n", encoding="utf-8")
    subprocess.run(
        ["debugfs", "-w", "-R", f"write {root_sentinel} /etc/aura-restore-sentinel", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    os_release_seed = LOG_DIR / f"aura-{args.arch}-rescue-os-release"
    os_release_seed.write_text(
        f'NAME="Aura OS QEMU rescue test"\nID=aura\nVERSION_ID="{args.arch}"\n',
        encoding="utf-8",
    )
    subprocess.run(
        ["debugfs", "-w", "-R", f"write {os_release_seed} /etc/os-release", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    efi_loader = {
        "x86_64": "BOOTX64.EFI",
        "aarch64": "BOOTAA64.EFI",
        "riscv64": "BOOTRISCV64.EFI",
    }[args.arch]
    efi_sentinel = LOG_DIR / f"aura-{args.arch}-restore-efi-sentinel"
    efi_sentinel.write_text(f"AURA-RESTORE-EFI-{args.arch}\n", encoding="utf-8")
    subprocess.run(["mmd", "-i", str(efi_disk), "::/EFI"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["mmd", "-i", str(efi_disk), "::/EFI/BOOT"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(
        ["mcopy", "-i", str(efi_disk), str(efi_sentinel), f"::/EFI/BOOT/{efi_loader}"],
        check=True, stdout=subprocess.DEVNULL,
    )

    print(f"Validating offline read-only rescue mode for {args.arch} from {iso}")
    backup_set = run_offline_rescue(args.arch, iso, disk, efi_disk, backup_disk)
    print(f"Offline rescue backup validated: {backup_set}")
    print("Checking backup compatibility without writing to any filesystem.")
    run_offline_restore(args.arch, iso, disk, efi_disk, backup_disk, verify_only=True)

    # Simulate damaged files after the backup was made. The restore test must
    # recover both the root sentinel and the EFI fallback-loader payload.
    corrupted_root = LOG_DIR / f"aura-{args.arch}-corrupted-root-sentinel"
    corrupted_root.write_text("AURA-RESTORE-ROOT-CORRUPTED\n", encoding="utf-8")
    subprocess.run(
        ["debugfs", "-w", "-R", "rm /etc/aura-restore-sentinel", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["debugfs", "-w", "-R", f"write {corrupted_root} /etc/aura-restore-sentinel", str(disk)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    corrupted_efi = LOG_DIR / f"aura-{args.arch}-corrupted-efi-sentinel"
    corrupted_efi.write_text("AURA-RESTORE-EFI-CORRUPTED\n", encoding="utf-8")
    subprocess.run(
        ["mcopy", "-o", "-i", str(efi_disk), str(corrupted_efi), f"::/EFI/BOOT/{efi_loader}"],
        check=True, stdout=subprocess.DEVNULL,
    )
    print("Validating explicit offline restore after simulated root and EFI damage.")
    run_offline_restore(args.arch, iso, disk, efi_disk, backup_disk)
    print("Offline rescue backup and restore passed; backup media remained unchanged during restore.")
    secure_boot = args.secure_boot
    if secure_boot:
        print(f"QEMU firmware Secure Boot is enforced for {args.arch}.")
    print(f"Installing {args.arch} from {iso} to disposable QEMU disk {disk}")
    run_installer(args.arch, iso, disk, secure_boot=secure_boot)
    print("Installer completed; booting the installed target disk without the ISO.")
    run_installed_boot(args.arch, disk, secure_boot=secure_boot)
    print("Normal boot passed; validating the authenticated minimal Recovery Mode.")
    run_recovery_boot(args.arch, disk)
    if secure_boot:
        print(
            "Skipping mutable-grubenv rollback injection: installed Secure Boot uses "
            "signed manual fallback selection (ADR 0023)."
        )
    else:
        print("Testing one-shot kernel failure and known-good GRUB fallback.")
        run_failed_kernel_candidate_rollback(args.arch, disk)
    metadata = write_disk_metadata(args.arch, disk, iso)
    print(f"Installed-disk partition metadata: {metadata}")
    print(f"Aura OS {args.arch}: install, UUID root boot, first user, login, network and shutdown passed.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, pexpect.ExceptionPexpect, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
