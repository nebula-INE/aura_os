#!/bin/sh
# Optional full-screen installer UI. Storage discovery and writes remain in install.sh.
# Keep a plain-text fallback for serial consoles and automated integration tests.

aura_ui_is_dialog() {
    [ "${AURA_INSTALLER_UI:-text}" = "dialog" ] &&
        command -v dialog >/dev/null 2>&1 &&
        [ -t 0 ]
}

aura_ui_message() {
    title=$1
    message=$2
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
    aura_ui_is_dialog || return 2
    dialog --clear --stdout --title "$title" --menu "$prompt" 18 78 8 "$@"
}

aura_ui_input() {
    title=$1
    prompt=$2
    initial_value=${3:-}
    aura_ui_is_dialog || return 2
    dialog --clear --stdout --title "$title" --inputbox "$prompt" 10 76 "$initial_value"
}

aura_ui_progress() {
    message=$1
    if aura_ui_is_dialog; then
        dialog --clear --title "Installing Aura OS" --infobox "$message" 8 74 || true
    else
        printf '\n[Aura OS] %s\n' "$message"
    fi
}

aura_ui_error() {
    message=$1
    if aura_ui_is_dialog; then
        dialog --clear --title "Installation stopped" --msgbox "$message" 12 76 || true
    else
        printf '[Aura OS] ERROR: %s\n' "$message" >&2
    fi
}
