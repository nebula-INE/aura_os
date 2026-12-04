#!/bin/sh
# Unified, text-based recovery entry point for Aura OS installer media.
set -u

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
LC_ALL=C
export LC_ALL
umask 077

SCRIPT_DIR=/usr/lib/aura/installer
ROOT_MOUNT_BASE=/mnt/aura-rescue

fail() {
    printf '[Aura Recovery Center] ERROR: %s\n' "$*" >&2
    exit 1
}

[ "$(id -u)" = 0 ] || fail 'Recovery Center must run as root.'

pause_for_menu() {
    echo
    printf 'Press Enter to return to Recovery Center: '
    IFS= read -r _ || true
}

run_action() {
    action_name=$1
    script_name=$2
    shift 2
    script_path="$SCRIPT_DIR/$script_name"

    echo
    printf '=== %s ===\n' "$action_name"
    if [ ! -f "$script_path" ]; then
        printf 'This feature is not present in this rescue image: %s\n' "$script_name"
        pause_for_menu
        return 0
    fi

    /bin/sh "$script_path" "$@"
    action_status=$?
    if [ "$action_status" -eq 0 ]; then
        printf '\n[Aura Recovery Center] %s finished.\n' "$action_name"
    else
        printf '\n[Aura Recovery Center] %s exited with status %s. No further action was taken by the menu.\n' \
            "$action_name" "$action_status"
    fi
    pause_for_menu
    return 0
}

show_system_overview() {
    echo
    echo '=== Installed Aura systems ==='
    found_root=0
    for root in "$ROOT_MOUNT_BASE"/root-*; do
        [ -d "$root" ] || continue
        findmnt --mountpoint "$root" >/dev/null 2>&1 || continue
        found_root=1
        printf '\nMount: %s\n' "$root"
        findmnt -n -o SOURCE,FSTYPE,OPTIONS --target "$root" 2>&1 || true
        if [ -r "$root/etc/os-release" ]; then
            sed -n '/^PRETTY_NAME=/p; /^VERSION=/p' "$root/etc/os-release"
        fi
        if [ -r "$root/var/lib/aura/install-manifest" ]; then
            sed -n '/^architecture=/p; /^kernel_release=/p; /^root_uuid=/p' \
                "$root/var/lib/aura/install-manifest"
        fi
    done
    [ "$found_root" -eq 1 ] || echo 'No mounted Aura root filesystem is available.'

    echo
    echo '=== Block devices ==='
    lsblk --paths --output NAME,TYPE,SIZE,FSTYPE,LABEL,UUID,RO 2>&1 || true
    echo
    echo '=== Mounted filesystems ==='
    findmnt --output TARGET,SOURCE,FSTYPE,OPTIONS 2>&1 || true
    pause_for_menu
}

cat <<'BANNER'

============================================================
                 Aura OS Recovery Center
============================================================
Installed Aura filesystems are inspected read-only.
Backup and restore tools perform their own device checks.
No automatic filesystem repair or bootloader rewrite is offered.
BANNER

echo 'AURA_RECOVERY_CENTER_READY'

while :; do
    cat <<'MENU'

  1) Inspect installed system and storage
  2) Create a system backup
  3) Verify an existing backup
  4) Restore a system backup (destructive)
  5) Create an offline diagnostic report
  6) Open advanced rescue shell
  7) Collect a read-only hardware report
  8) Power off

MENU
    printf 'Select Recovery Center action [1-8]: '
    IFS= read -r choice || exit 0

    case "$choice" in
        1)
            show_system_overview
            ;;
        2)
            run_action 'Create system backup' backup.sh
            ;;
        3)
            run_action 'Verify backup (read-only)' restore.sh --verify-only
            ;;
        4)
            echo
            echo 'WARNING: Restore overwrites the selected Aura installation.'
            echo 'The backup remains mounted read-only. The wizard checks the'
            echo 'original filesystem UUID and requires two typed confirmations.'
            run_action 'Restore system backup' restore.sh
            ;;
        5)
            run_action 'Collect offline diagnostics' diagnose.sh --output aura-rescue-report.tar.gz
            ;;
        6)
            echo
            echo 'Opening the advanced rescue shell. Installed Aura filesystems'
            echo 'remain mounted read-only unless an existing tool explicitly'
            echo 'performs its separately confirmed operation.'
            PS1='[Aura offline rescue]# '
            export PS1
            exec /bin/sh -i
            ;;
        7)
            run_action 'Collect read-only hardware inventory' hardware-report.sh
            ;;
        8)
            echo
            printf 'Type POWER OFF to shut down this rescue environment: '
            IFS= read -r confirmation || exit 0
            if [ "$confirmation" = 'POWER OFF' ]; then
                poweroff --force --force
                exit $?
            fi
            echo 'Power-off cancelled.'
            pause_for_menu
            ;;
        *)
            echo 'Invalid selection. Choose a number from 1 to 8.'
            ;;
    esac
done
