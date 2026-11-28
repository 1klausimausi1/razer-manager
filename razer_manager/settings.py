# SPDX-License-Identifier: GPL-3.0-or-later
"""Programmeinstellungen (~/.config/razer-manager/settings.json) und Autostart."""
from __future__ import annotations

import copy
import json
import os
import shutil

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "razer-manager")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
AUTOSTART_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                              "autostart", "razer-manager.desktop")

DEFAULTS = {
    "language": "auto",          # auto | de | en
    "keyboard_layout": "auto",   # auto | de | us  (Tastenbeschriftung und Makros)
    "osd": True,                 # DPI-Wechsel einblenden
    "close_to_tray": True,       # Schließen -> im Hintergrund weiterlaufen
    "light_mode": "hardware",    # "hardware" oder "software"
    "hardware_light": {"effect": "Spektrum", "color": [0, 255, 0], "direction": 1, "brightness": 70},
    "software_light": {"effect": "Atmen", "color1": [0, 255, 0], "color2": [0, 0, 255],
                       "speed": 5, "brightness": 100, "zones": [1, 4, 10]},
    "lock_off": True,            # Licht aus bei Bildschirmsperre
    # DPI-Stufenfarben: mode = off | flash (Leiste blitzt kurz) | wheel (Mausrad dauerhaft) | both
    "stage_colors": {"mode": "flash", "sniper": True, "sniper_color": [255, 0, 0],
                     "colors": [[0, 80, 255], [0, 220, 255], [0, 255, 60], [255, 200, 0], [255, 40, 0]]},
    # Automatisches Profil pro Programm (Programm = KWin resourceClass)
    "auto_profiles": {"enabled": False, "rules": []},
    "stats": True,               # Klick-Statistik mitzählen
    "pc_actions": {},            # Tastenkombination (z. B. "00:69" = F14) -> PC-Aktion
    # Blinken bei Benachrichtigungen; apps = leer (alle) oder Kommaliste von Programmnamen
    "notify_blink": {"enabled": True, "color": [255, 140, 0], "times": 3, "apps": ""},
    "chatter_warn": True,        # vor prellenden Maustasten warnen
    # Maus-Wiggler: nach `interval` Sekunden ohne Mausbewegung 1 Pixel hin und zurück
    "wiggler": {"enabled": False, "interval": 60, "auto_off_min": 120, "mode": "invisible", "size": 40,
                "speed": 1.0, "only_idle": True, "rec_seconds": 10, "rec_wheel": True, "rec_clicks": False},
}


def secure_write(path: str, text: str):
    """Atomar schreiben, nur für den eigenen Benutzer lesbar (0600) – Makros können Persönliches enthalten."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def secure_existing():
    """Bestehende Konfiguration nachträglich absichern (Ordner 0700, Dateien 0600)."""
    if not os.path.isdir(CONFIG_DIR):
        return
    for root, dirs, files in os.walk(CONFIG_DIR):
        try:
            os.chmod(root, 0o700)
            for fn in files:
                os.chmod(os.path.join(root, fn), 0o600)
        except OSError:
            pass


def load() -> dict:
    data = copy.deepcopy(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            stored = json.load(f)
        for k, v in stored.items():
            if isinstance(v, dict) and isinstance(data.get(k), dict):
                data[k].update(v)
            else:
                data[k] = v
    except (OSError, ValueError):
        pass
    return data


def save(data: dict):
    secure_write(SETTINGS_FILE, json.dumps(data, indent=1))


def autostart_enabled() -> bool:
    return os.path.exists(AUTOSTART_FILE)


def set_autostart(on: bool):
    if not on:
        try:
            os.remove(AUTOSTART_FILE)
        except FileNotFoundError:
            pass
        return
    exe = shutil.which("razer-manager") or os.path.expanduser("~/.local/bin/razer-manager")
    os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
    with open(AUTOSTART_FILE, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Razer Manager\n"
                f"Exec={exe} --tray\nIcon=input-mouse\nX-KDE-autostart-after=panel\n"
                "Comment=Razer Manager in the background (DPI display, software light effects)\n"
                "Comment[de]=Razer Manager im Hintergrund (DPI-Anzeige, Software-Lichteffekte)\n")
