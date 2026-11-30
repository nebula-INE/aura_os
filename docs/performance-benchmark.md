# Aura OS performance benchmark

## Purpose

The benchmark collector records a small, dependency-light snapshot of system
performance for repeatable comparisons. It is intended to establish a baseline
before desktop, service, memory, and boot-time optimization. It does not tune
the system or change persistent configuration.

The script uses Bash and standard Linux tools. It does not require Python,
root privileges, a network connection, or additional packages.

## Capture a snapshot

After booting the system and allowing background startup activity to settle,
run:

```sh
bash scripts/aura-benchmark.sh capture /var/tmp/aura-baseline.tsv 30
```

The collector samples `MemAvailable` once per second, measures CPU busy time
from `/proc/stat` over the same interval, and records:

- OS release, architecture, kernel release, CPU model, and online CPU count
- total RAM and minimum/average/maximum available RAM
- average CPU busy percentage and 1/5/15-minute load averages
- uptime, running process count, and active systemd service count
- total boot time when `systemd-analyze time` is available

Reports are created with mode 0600 and the tool refuses to overwrite an existing
report. It deliberately excludes hostnames, IP addresses, usernames, journals,
and process command lines.

## Optional storage write test

A disk write test is disabled by default. To opt in, pass a size in MiB and an
existing writable temporary directory:

```sh
bash scripts/aura-benchmark.sh capture /var/tmp/aura-io.tsv 30 64 /var/tmp
```

This writes at most 64 MiB to a uniquely named temporary file, requests
`fdatasync`, records sequential write throughput, and removes the file. It
does not test random I/O, read latency, or sustained thermal throttling. Do not
run it on a filesystem with critically low free space.

## Compare snapshots

```sh
bash scripts/aura-benchmark.sh compare /var/tmp/linux-mint.tsv /var/tmp/aura-os.tsv
```

The comparison reports relative changes for available memory, CPU busy
percentage, boot time, and optional write throughput. Positive changes are not
universally better: available memory and write throughput are higher-is-better;
CPU busy percentage and boot time are lower-is-better.

## Fair comparison protocol

For a meaningful Linux Mint comparison:

1. Use the same physical device, firmware settings, power profile, display
   resolution, peripherals, and AC/battery state.
2. Use the same architecture and equivalent installed application set.
3. Boot normally, wait five minutes after login, close interactive workloads,
   then capture a 30-second sample.
4. Repeat at least three times per OS and compare the median values rather
   than relying on one run.
5. Keep QEMU results separate from physical-device results. Match virtual CPU,
   RAM, disk, firmware, and display configuration when comparing VMs.
6. Record the report files and the test conditions together. Do not claim
   hardware compatibility or a performance advantage from QEMU-only results.

The project's 512 MiB idle-memory objective is a target to measure, not a
current performance claim. Compare `memory_available_avg_kib` together with
`memory_total_kib` and the active service count; available memory alone is
not a complete measure of working-set size or responsiveness.

## Limitations

- CPU busy percentage is a system-wide interval average, not per-process
  profiling.
- `MemAvailable` is the kernel's estimate of memory available without
  swapping; it is not identical to application RSS or used memory.
- Boot time is unavailable when systemd-analyze cannot read the completed
  boot's timing data.
- The optional write test measures a sequential write plus flush and is
  sensitive to filesystem, cache, device, and power-state behavior.
- GPU rendering, compositor frame times, input latency, suspend/resume,
  application launch latency, and energy consumption are not yet measured.
