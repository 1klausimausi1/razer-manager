#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Installs Razer Manager for the current user / Installiert den Razer Manager für den aktuellen Benutzer.
#   ./install.sh            install / installieren
#   ./install.sh --remove   uninstall / deinstallieren
set -euo pipefail
case "${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}" in de*) DE=1 ;; *) DE=0 ;; esac
msg() { if [[ $DE == 1 ]]; then echo "$1"; else echo "$2"; fi; }
SRC="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/.local/share/razer-manager"
BIN="$HOME/.local/bin"
DESK="$HOME/.local/share/applications"
RULE=/etc/udev/rules.d/70-razer-manager.rules

if [[ "${1:-}" == "--remove" ]]; then
    rm -rf "$APP" "$BIN/razer-manager" "$BIN/razer-manager-cli" "$DESK/razer-manager.desktop"
    [[ -f "$RULE" ]] && sudo rm -f "$RULE" && sudo udevadm control --reload-rules
    msg "Razer Manager entfernt." "Razer Manager removed."
    exit 0
fi

mkdir -p "$APP" "$BIN" "$DESK"
rm -rf "$APP/razer_manager"
cp -r "$SRC/razer_manager" "$APP/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +

cat > "$BIN/razer-manager" <<EOS
#!/bin/sh
PYTHONPATH="$APP" exec python3 -m razer_manager "\$@"
EOS
cat > "$BIN/razer-manager-cli" <<EOS
#!/bin/sh
PYTHONPATH="$APP" exec python3 -m razer_manager.cli "\$@"
EOS
chmod +x "$BIN/razer-manager" "$BIN/razer-manager-cli"
sed "s|^Exec=.*|Exec=$BIN/razer-manager|" "$SRC/razer-manager.desktop" > "$DESK/razer-manager.desktop"

if ! python3 -c "import PyQt6" 2>/dev/null; then
    msg "Hinweis: PyQt6 fehlt – installieren mit: sudo dnf install python3-pyqt6 (Debian/Ubuntu: sudo apt install python3-pyqt6)" \
        "Note: PyQt6 is missing – install with: sudo dnf install python3-pyqt6 (Debian/Ubuntu: sudo apt install python3-pyqt6)"
fi

# udev-Regel, damit der Zugriff auch nach Updates/Neustarts ohne root klappt
# nur neu installieren, wenn sich die Regel selbst geändert hat (Kommentare zählen nicht)
rule_body() { grep -v '^[[:space:]]*#' "$1" 2>/dev/null | sed '/^[[:space:]]*$/d'; }
if [[ ! -f "$RULE" ]] || [[ "$(rule_body "$SRC/70-razer-manager.rules")" != "$(rule_body "$RULE")" ]]; then
    msg "Für den Mauszugriff ohne root wird eine udev-Regel installiert (einmalig sudo):" \
        "Installing a udev rule so the mouse can be used without root (sudo, once):"
    sudo install -m 644 "$SRC/70-razer-manager.rules" "$RULE"
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=hidraw
fi

msg "Fertig. Starten über das Startmenü (\"Razer Manager\") oder mit: razer-manager" \
    "Done. Start from the application menu (\"Razer Manager\") or with: razer-manager"
