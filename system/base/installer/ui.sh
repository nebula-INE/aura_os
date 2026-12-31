#!/bin/sh
# Installer presentation layer. All storage discovery and destructive writes
# remain in install.sh; graphical UI is an optional installer-only frontend.

aura_ui_is_dialog() {
    [ "${AURA_INSTALLER_UI:-text}" = "dialog" ] &&
        command -v dialog >/dev/null 2>&1 &&
        [ -t 0 ]
}

aura_ui_is_graphical() {
    [ "${AURA_INSTALLER_UI:-text}" = "graphical" ] &&
        command -v cage >/dev/null 2>&1 &&
        command -v zenity >/dev/null 2>&1 &&
        [ -S /run/seatd.sock ] &&
        [ -n "${XDG_RUNTIME_DIR:-}" ]
}

aura_ui_is_guided() {
    aura_ui_is_dialog || aura_ui_is_graphical
}

aura_ui_expand_newlines() {
    printf '%s' "$1" | awk '{ gsub(/\\n/, sprintf("%c", 10)); printf "%s", $0 }'
}

aura_ui_graphical_run() {
    aura_ui_is_graphical || return 127
    # openvt gives the kiosk compositor a real virtual terminal even when the
    # installer itself was started by PID 1 on /dev/console.
    openvt -f -s -- cage -s -- "$@" 2>>/run/aura-graphical-ui.log
}

aura_ui_prepare_graphical() {
    command -v cage >/dev/null 2>&1 || return 1
    command -v zenity >/dev/null 2>&1 || return 1
    command -v seatd >/dev/null 2>&1 || return 1
    command -v openvt >/dev/null 2>&1 || return 1

    graphics_device=0
    for graphics_card in /dev/dri/card*; do
        if [ -c "$graphics_card" ]; then
            graphics_device=1
            break
        fi
    done
    [ "$graphics_device" -eq 1 ] || return 1

    # GTK + a Wayland compositor needs more memory than the console installer.
    # Low-memory systems keep the light-weight dialog/text installation path.
    available_kib="$(awk '$1 == "MemAvailable:" { print $2; exit }' /proc/meminfo 2>/dev/null || echo 0)"
    case "$available_kib" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$available_kib" -ge 786432 ] || return 1

    mkdir -p /run/aura-installer-runtime
    chmod 0700 /run/aura-installer-runtime
    export XDG_RUNTIME_DIR=/run/aura-installer-runtime
    export LIBSEAT_BACKEND=seatd
    export SEATD_SOCK=/run/seatd.sock
    export GDK_BACKEND=wayland
    export WLR_RENDERER_ALLOW_SOFTWARE=1

    if [ ! -S /run/seatd.sock ]; then
        seatd -g video -l error >/run/aura-seatd.log 2>&1 &
        printf '%s\n' "$!" > /run/aura-seatd.pid
        wait_count=0
        while [ "$wait_count" -lt 5 ] && [ ! -S /run/seatd.sock ]; do
            sleep 1
            wait_count=$((wait_count + 1))
        done
    fi
    [ -S /run/seatd.sock ] || return 1

    AURA_INSTALLER_UI=graphical
    export AURA_INSTALLER_UI

    # This is both a backend smoke test and the first visible confirmation that
    # the graphical session is working. If it cannot start, the caller falls
    # back to the console UI before any disk is selected.
    aura_ui_graphical_run zenity --info --no-markup \
        --title="Aura OS installer" \
        --text="The graphical installer is ready. Select Continue to begin." \
        --width=720
}

aura_ui_message() {
    title=$1
    message=$2
    if aura_ui_is_graphical; then
        graphical_message="$(aura_ui_expand_newlines "$message")"
        aura_ui_graphical_run zenity --info --no-markup \
            --title="$title" --text="$graphical_message" --width=820
        return $?
    fi
    if aura_ui_is_dialog; then
        dialog --clear --title "$title" --msgbox "$message" 14 76
    else
        printf '\n=== %s ===\n%s\n' "$title" "$message"
    fi
}

aura_ui_menu() {
    title=$1
    prompt=$2
    shift 2
    if aura_ui_is_graphical; then
        aura_ui_graphical_run zenity --list --no-markup \
            --title="$title" --text="$prompt" \
            --column=ID --column=Disk --hide-column=1 --print-column=1 \
            --width=1000 --height=640 "$@"
        return $?
    fi
    aura_ui_is_dialog || return 2
    dialog --clear --stdout --title "$title" --menu "$prompt" 18 78 8 "$@"
}

aura_ui_input() {
    title=$1
    prompt=$2
    initial_value=${3:-}
    if aura_ui_is_graphical; then
        aura_ui_graphical_run zenity --entry --no-markup \
            --title="$title" --text="$prompt" \
            --entry-text="$initial_value" --width=820
        return $?
    fi
    aura_ui_is_dialog || return 2
    dialog --clear --stdout --title "$title" --inputbox "$prompt" 10 76 "$initial_value"
}

aura_ui_progress() {
    message=$1
    if aura_ui_is_graphical; then
        aura_ui_graphical_run zenity --info --no-markup --timeout=2 \
            --title="Installing Aura OS" --text="$message" --width=760 >/dev/null || true
        return 0
    fi
    if aura_ui_is_dialog; then
        dialog --clear --title "Installing Aura OS" --infobox "$message" 8 74 || true
    else
        printf '\n[Aura OS] %s\n' "$message"
    fi
}

aura_ui_error() {
    message=$1
    if aura_ui_is_graphical; then
        graphical_message="$(aura_ui_expand_newlines "$message")"
        aura_ui_graphical_run zenity --error --no-markup \
            --title="Installation stopped" --text="$graphical_message" --width=820 || \
            printf '[Aura OS] ERROR: %s\n' "$message" >&2
    elif aura_ui_is_dialog; then
        dialog --clear --title "Installation stopped" --msgbox "$message" 12 76 || true
    else
        printf '[Aura OS] ERROR: %s\n' "$message" >&2
    fi
}
