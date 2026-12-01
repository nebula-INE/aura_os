#!/usr/bin/env bash
set -Eeuo pipefail

PROC_ROOT="${AURA_BENCHMARK_PROC_ROOT:-/proc}"
OS_RELEASE_FILE="${AURA_BENCHMARK_OS_RELEASE_FILE:-/etc/os-release}"
REPORT_TMP=""
IO_TMP=""

cleanup() {
  [[ -z "$REPORT_TMP" ]] || rm -f -- "$REPORT_TMP"
  [[ -z "$IO_TMP" ]] || rm -f -- "$IO_TMP"
}
trap cleanup EXIT HUP INT TERM

usage() {
  cat <<'EOF'
Aura OS performance benchmark

Capture a snapshot:
  bash scripts/aura-benchmark.sh capture OUTPUT.tsv [SAMPLE_SECONDS] [IO_MIB] [IO_DIRECTORY]

Compare two snapshots:
  bash scripts/aura-benchmark.sh compare BASELINE.tsv CANDIDATE.tsv

SAMPLE_SECONDS defaults to 30 (1..3600).
IO_MIB defaults to 0, which disables disk writes. Set 1..1024 to opt into
a temporary sequential-write test. The temporary file is fsync'ed and removed.
EOF
}

sanitize() {
  printf '%s' "${1:-}" | tr '\t\r\n' '   '
}

read_meminfo() {
  awk '
    $1 == "MemTotal:" { total = $2 }
    $1 == "MemAvailable:" { available = $2; have_available = 1 }
    END {
      if (total > 0 && have_available) {
        printf "%d %d\n", total, available
      } else {
        exit 1
      }
    }
  ' "$PROC_ROOT/meminfo"
}

read_cpu_counters() {
  awk '
    $1 == "cpu" {
      total = 0
      for (i = 2; i <= 9 && i <= NF; i++) total += $i
      idle = $5 + $6
      printf "%.0f %.0f\n", total, idle
      found = 1
      exit
    }
    END { if (!found) exit 1 }
  ' "$PROC_ROOT/stat"
}

capture() {
  local output="${1:-}"
  local sample_seconds="${2:-30}"
  local io_mib="${3:-0}"
  local io_directory="${4:-/var/tmp}"
  local sample_count=0
  local mem_total=0 mem_available=0 mem_min="" mem_max=0 mem_sum=0
  local cpu_start_total=0 cpu_start_idle=0 cpu_end_total=0 cpu_end_idle=0
  local cpu_busy_pct="unavailable"
  local os_name="unknown" cpu_model="unknown" load_average="unavailable"
  local uptime_seconds="unavailable" process_count="unavailable"
  local active_services="unavailable" boot_total_seconds="unavailable"
  local write_mib_per_second="not_measured"
  local now tmp_dir

  [[ -n "$output" ]] || { echo "error: output path is required." >&2; return 2; }
  [[ "$sample_seconds" =~ ^[0-9]+$ ]] && (( sample_seconds >= 1 && sample_seconds <= 3600 )) || {
    echo "error: SAMPLE_SECONDS must be an integer from 1 to 3600." >&2
    return 2
  }
  [[ "$io_mib" =~ ^[0-9]+$ ]] && (( io_mib <= 1024 )) || {
    echo "error: IO_MIB must be an integer from 0 to 1024." >&2
    return 2
  }
  [[ ! -e "$output" ]] || {
    echo "error: refusing to overwrite existing report: $output" >&2
    return 1
  }
  [[ -r "$PROC_ROOT/meminfo" && -r "$PROC_ROOT/stat" ]] || {
    echo "error: required Linux procfs files are unavailable under $PROC_ROOT." >&2
    return 1
  }

  tmp_dir="$(dirname -- "$output")"
  mkdir -p -- "$tmp_dir"
  REPORT_TMP="$(mktemp "${output}.tmp.XXXXXX")"

  read -r cpu_start_total cpu_start_idle < <(read_cpu_counters)
  for ((sample = 0; sample <= sample_seconds; sample++)); do
    read -r mem_total mem_available < <(read_meminfo)
    if [[ -z "$mem_min" ]] || (( mem_available < mem_min )); then
      mem_min="$mem_available"
    fi
    (( mem_available > mem_max )) && mem_max="$mem_available"
    mem_sum=$((mem_sum + mem_available))
    sample_count=$((sample_count + 1))
    if (( sample < sample_seconds )); then
      sleep 1
    fi
  done
  read -r cpu_end_total cpu_end_idle < <(read_cpu_counters)

  if (( cpu_end_total > cpu_start_total )); then
    cpu_busy_pct="$(
      awk -v total="$((cpu_end_total - cpu_start_total))" \
          -v idle="$((cpu_end_idle - cpu_start_idle))" \
          'BEGIN { printf "%.2f", 100 * (total - idle) / total }'
    )"
  fi

  if [[ -r "$OS_RELEASE_FILE" ]]; then
    os_name="$(awk -F= '$1 == "PRETTY_NAME" { sub(/^"/, "", $2); sub(/"$/, "", $2); print $2; exit }' "$OS_RELEASE_FILE")"
    os_name="${os_name:-unknown}"
  fi
  if [[ -r "$PROC_ROOT/cpuinfo" ]]; then
    cpu_model="$(awk -F: '/^(model name|Model|Hardware|Processor)[[:space:]]*:/ { sub(/^[[:space:]]+/, "", $2); print $2; exit }' "$PROC_ROOT/cpuinfo")"
    cpu_model="${cpu_model:-unknown}"
  fi
  if [[ -r "$PROC_ROOT/loadavg" ]]; then
    load_average="$(awk '{ print $1 " " $2 " " $3 }' "$PROC_ROOT/loadavg")"
  fi
  if [[ -r "$PROC_ROOT/uptime" ]]; then
    uptime_seconds="$(awk '{ print $1 }' "$PROC_ROOT/uptime")"
  fi
  if command -v find >/dev/null 2>&1; then
    process_count="$(find "$PROC_ROOT" -mindepth 1 -maxdepth 1 -type d -regex '.*/[0-9]+' | wc -l | awk '{$1=$1; print}')"
  fi
  if command -v systemctl >/dev/null 2>&1; then
    active_services="$(LC_ALL=C systemctl list-units --type=service --state=running --no-legend --no-pager 2>/dev/null | wc -l | awk '{$1=$1; print}')"
  fi
  if command -v systemd-analyze >/dev/null 2>&1; then
    boot_output="$(LC_ALL=C systemd-analyze time --no-pager 2>/dev/null || true)"
    boot_total_seconds="$(printf '%s\n' "$boot_output" | sed -nE 's/.*= ([0-9]+([.][0-9]+)?)s.*/\1/p' | head -n 1)"
    boot_total_seconds="${boot_total_seconds:-unavailable}"
  fi

  if (( io_mib > 0 )); then
    [[ -d "$io_directory" && -w "$io_directory" ]] || {
      echo "error: IO_DIRECTORY must exist and be writable: $io_directory" >&2
      return 1
    }
    command -v dd >/dev/null 2>&1 && command -v date >/dev/null 2>&1 || {
      echo "error: dd and date are required for the optional I/O test." >&2
      return 1
    }
    IO_TMP="$(mktemp "$io_directory/aura-benchmark.XXXXXX")"
    local start_ns end_ns elapsed_ns
    start_ns="$(date +%s%N)"
    dd if=/dev/zero of="$IO_TMP" bs=1M count="$io_mib" conv=fdatasync status=none
    end_ns="$(date +%s%N)"
    rm -f -- "$IO_TMP"
    IO_TMP=""
    if [[ "$start_ns" =~ ^[0-9]+$ && "$end_ns" =~ ^[0-9]+$ ]] && (( end_ns > start_ns )); then
      elapsed_ns=$((end_ns - start_ns))
      write_mib_per_second="$(awk -v mib="$io_mib" -v ns="$elapsed_ns" 'BEGIN { printf "%.2f", mib * 1000000000 / ns }')"
    fi
  fi

  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  {
    printf '# aura-benchmark-v1\n'
    printf 'metric\tvalue\n'
    printf 'captured_at_utc\t%s\n' "$now"
    printf 'os_name\t%s\n' "$(sanitize "$os_name")"
    printf 'architecture\t%s\n' "$(uname -m)"
    printf 'kernel_release\t%s\n' "$(uname -r)"
    printf 'cpu_model\t%s\n' "$(sanitize "$cpu_model")"
    printf 'cpu_count\t%s\n' "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo unavailable)"
    printf 'sample_seconds\t%s\n' "$sample_seconds"
    printf 'memory_total_kib\t%s\n' "$mem_total"
    printf 'memory_available_min_kib\t%s\n' "$mem_min"
    printf 'memory_available_avg_kib\t%s\n' "$(awk -v sum="$mem_sum" -v count="$sample_count" 'BEGIN { printf "%.0f", sum / count }')"
    printf 'memory_available_max_kib\t%s\n' "$mem_max"
    printf 'cpu_busy_pct\t%s\n' "$cpu_busy_pct"
    printf 'load_average_1_5_15\t%s\n' "$(sanitize "$load_average")"
    printf 'uptime_seconds\t%s\n' "$uptime_seconds"
    printf 'running_processes\t%s\n' "$process_count"
    printf 'active_services\t%s\n' "$active_services"
    printf 'boot_total_seconds\t%s\n' "$boot_total_seconds"
    printf 'write_mib_per_second\t%s\n' "$write_mib_per_second"
  } > "$REPORT_TMP"

  chmod 0600 "$REPORT_TMP"
  mv -n -- "$REPORT_TMP" "$output"
  if [[ -e "$REPORT_TMP" ]]; then
    echo "error: report appeared concurrently; refusing to overwrite: $output" >&2
    return 1
  fi
  REPORT_TMP=""
  printf 'Aura benchmark report: %s\n' "$output"
}

compare() {
  local baseline="${1:-}" candidate="${2:-}"
  [[ -f "$baseline" && -f "$candidate" ]] || {
    echo "error: compare requires two existing TSV reports." >&2
    return 2
  }
  awk -F '\t' '
    FNR == NR {
      if ($1 !~ /^#/ && $1 != "metric" && NF >= 2) baseline[$1] = $2
      next
    }
    {
      if ($1 !~ /^#/ && $1 != "metric" && NF >= 2) candidate[$1] = $2
    }
    function report(name, direction, b, c, delta, outcome) {
      b = baseline[name]
      c = candidate[name]
      if (b !~ /^-?[0-9]+([.][0-9]+)?$/ || c !~ /^-?[0-9]+([.][0-9]+)?$/) {
        printf "%s\t%s\t%s\tunavailable\t%s\n", name, b ? b : "missing", c ? c : "missing", direction
        return
      }
      if (b == 0) {
        printf "%s\t%s\t%s\tundefined\t%s\n", name, b, c, direction
        return
      }
      delta = (c - b) * 100 / b
      if ((direction == "higher" && delta > 0) || (direction == "lower" && delta < 0)) outcome = "improved"
      else if (delta == 0) outcome = "unchanged"
      else outcome = "regressed"
      printf "%s\t%s\t%s\t%.2f%% (%s)\t%s\n", name, b, c, delta, outcome, direction
    }
    END {
      if (baseline["architecture"] != "" && candidate["architecture"] != "" &&
          baseline["architecture"] != candidate["architecture"]) {
        print "error: cannot compare different architectures" > "/dev/stderr"
        exit 2
      }
      if (baseline["cpu_model"] != "" && candidate["cpu_model"] != "" &&
          baseline["cpu_model"] != candidate["cpu_model"]) {
        print "warning: CPU models differ; treat this comparison as non-equivalent" > "/dev/stderr"
      }
      print "metric\tbaseline\tcandidate\tdelta\tdirection"
      report("memory_available_avg_kib", "higher")
      report("cpu_busy_pct", "lower")
      report("boot_total_seconds", "lower")
      report("write_mib_per_second", "higher")
    }
  ' "$baseline" "$candidate"
}

case "${1:-}" in
  capture)
    shift
    capture "$@"
    ;;
  compare)
    shift
    compare "$@"
    ;;
  -h|--help|help|"")
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
