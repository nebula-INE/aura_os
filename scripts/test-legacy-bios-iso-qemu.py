#!/usr/bin/env python3
"""Boot the x86-64 Legacy BIOS installer ISO through QEMU/SeaBIOS."""
from __future__ import annotations
import argparse
import sys
from pathlib import Path
import pexpect

ROOT = Path(__file__).resolve().parents[1]

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=ROOT / "build/qemu-installer/aura-x86_64-legacy-bios.log")
    args = parser.parse_args()
    iso = args.iso.resolve()
    if not iso.is_file() or iso.stat().st_size == 0:
        parser.error(f"Legacy BIOS ISO is missing or empty: {iso}")
    args.log.parent.mkdir(parents=True, exist_ok=True)
    child = pexpect.spawn(
        "qemu-system-x86_64",
        args=["-machine", "pc,accel=tcg", "-cpu", "qemu64", "-m", "2048",
              "-smp", "2", "-display", "none", "-serial", "stdio", "-monitor", "none",
              "-no-reboot", "-cdrom", str(iso), "-boot", "order=d"],
        cwd=str(ROOT), encoding="utf-8", codec_errors="replace", timeout=240,
    )
    child.logfile_read = args.log.open("w", encoding="utf-8")
    try:
        child.expect("AURA_MEDIA_SIGNATURE_OK", timeout=240)
        child.expect("Choose boot mode", timeout=60)
        child.sendline("i")
        child.expect("AURA_INSTALLER_READY", timeout=60)
        print("x86_64 Legacy BIOS installer boot passed under QEMU/SeaBIOS.")
    except Exception:
        if child.logfile_read:
            child.logfile_read.flush()
        try:
            print("\n".join(args.log.read_text(encoding="utf-8", errors="replace").splitlines()[-120:]), file=sys.stderr)
        except OSError:
            pass
        raise
    finally:
        if child.logfile_read:
            child.logfile_read.close()
        child.close(force=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
