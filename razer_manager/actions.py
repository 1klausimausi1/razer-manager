# SPDX-License-Identifier: GPL-3.0-or-later
"""PC-Aktionen für Maustasten.

Prinzip: Die Maus bekommt in der Firmware eine freie Tastenkombination (F14–F19, auch mit
Shift/Strg/Alt). Das Programm liest mit, wenn die Maus diese Kombination sendet, und führt
beim Loslassen der Taste die zugeordnete Aktion aus (Programm starten, Screenshot, Makro …).
F13 und F20–F23 sind unter KDE schon belegt (Werkzeuge, Mikrofon, Touchpad) und werden gemieden.
"""
from __future__ import annotations

import os
import select
import shlex
import subprocess
import threading

from PyQt6.QtDBus import QDBusConnection, QDBusInterface

# HID-Usages F14..F19 und Modifier-Bits (ohne, Shift, Strg, Alt)
SLOT_KEYS = [0x69, 0x6A, 0x6B, 0x6C, 0x6D, 0x6E]
SLOT_MODS = [0x00, 0x02, 0x01, 0x04]
SLOTS = [(m, k) for m in SLOT_MODS for k in SLOT_KEYS]

KWIN_ACTIONS = {
    "Overview": "Übersicht", "ExposeAll": "Alle Fenster zeigen", "Expose": "Fenster der Arbeitsfläche zeigen",
    "Grid View": "Rasteransicht der Arbeitsflächen", "Show Desktop": "Arbeitsfläche anzeigen",
    "Switch to Next Desktop": "Nächste Arbeitsfläche", "Switch to Previous Desktop": "Vorherige Arbeitsfläche",
    "Window Maximize": "Fenster maximieren", "Window Minimize": "Fenster minimieren",
    "Window Close": "Fenster schließen",
}
SCREENSHOT = {"region": ("Bereich auswählen", ["spectacle", "-r"]),
              "full": ("Ganzer Bildschirm", ["spectacle", "-f"]),
              "window": ("Aktives Fenster", ["spectacle", "-a"])}

ACTION_TYPES = {"launch": "Programm / Befehl starten", "kwin": "Fensteraktion (KDE)",
                "screenshot": "Screenshot", "lock": "Bildschirm sperren", "macro": "Makro / Textbaustein"}


def slot_key(mods: int, usage: int) -> str:
    return f"{mods:02x}:{usage:02x}"


def describe(action: dict) -> str:
    text = _describe_one(action)
    if action.get("hold"):
        text += "  ·  lang: " + _describe_one(action["hold"])
    return text


def _describe_one(action: dict) -> str:
    t = action.get("type")
    if t == "launch":
        return "Startet: " + (action.get("name") or action.get("command", "?"))
    if t == "kwin":
        return KWIN_ACTIONS.get(action.get("name"), action.get("name", "?"))
    if t == "screenshot":
        return "Screenshot: " + SCREENSHOT.get(action.get("mode", "region"), ("?",))[0]
    if t == "lock":
        return "Bildschirm sperren"
    if t == "macro":
        first = (action.get("macro") or "").strip().splitlines()
        return "Makro: " + (first[0][:30] + ("…" if len(first) > 1 or len(first[0]) > 30 else "") if first else "leer")
    return "PC-Aktion"


def run_action(action: dict) -> str | None:
    """Führt eine Aktion aus. Liefert eine Fehlermeldung oder None."""
    t = action.get("type")
    try:
        if t == "launch":
            cmd = action.get("command", "").strip()
            if not cmd:
                return "Kein Befehl angegeben"
            if cmd.endswith(".desktop") and os.path.exists(cmd):
                subprocess.Popen(["gio", "launch", cmd], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["sh", "-c", cmd], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif t == "kwin":
            iface = QDBusInterface("org.kde.kglobalaccel", "/component/kwin",
                                   "org.kde.kglobalaccel.Component", QDBusConnection.sessionBus())
            reply = iface.call("invokeShortcut", action.get("name", ""))
            if reply.errorMessage():
                return reply.errorMessage()
        elif t == "screenshot":
            subprocess.Popen(SCREENSHOT.get(action.get("mode", "region"), SCREENSHOT["region"])[1],
                             start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif t == "lock":
            subprocess.Popen(["loginctl", "lock-session"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif t == "macro":
            from .vkbd import VirtualKeyboard, parse_macro
            steps = parse_macro(action.get("macro", ""))
            missing = VirtualKeyboard.get().run(steps)
            if missing:
                return "Nicht tippbare Zeichen übersprungen: " + "".join(sorted(set(missing)))
        else:
            return f"Unbekannte Aktion {t}"
    except (OSError, ValueError) as e:
        return str(e)
    return None


def desktop_apps() -> list[tuple[str, str]]:
    """Installierte Programme (Name, Pfad der .desktop-Datei), alphabetisch."""
    dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/share/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
    apps, seen = [], set()
    for d in dirs:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(".desktop") or fn in seen:
                continue
            path = os.path.join(d, fn)
            name, hidden, in_entry = None, False, False
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("["):
                            in_entry = line == "[Desktop Entry]"
                            continue
                        if not in_entry:
                            continue
                        if line.startswith("Name[de]="):
                            name = line.split("=", 1)[1]
                        elif line.startswith("Name=") and name is None:
                            name = line.split("=", 1)[1]
                        elif line in ("NoDisplay=true", "Hidden=true"):
                            hidden = True
            except OSError:
                continue
            if name and not hidden:
                seen.add(fn)
                apps.append((name, path))
    return sorted(apps, key=lambda a: a[0].lower())


class KeyWatcher(threading.Thread):
    """Liest die Tastatur-Reports der Maus und meldet Drücken/Loslassen der Slot-Kombinationen."""

    def __init__(self, path: str, on_slot):
        super().__init__(daemon=True)
        self.path, self.on_slot = path, on_slot
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return
        held: dict[int, int] = {}       # Taste -> Modifier beim Drücken
        try:
            while not self._stop.is_set():
                r, _, _ = select.select([fd], [], [], 0.5)
                if not r:
                    continue
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if len(data) < 8:
                    continue
                mods, keys = data[0], {k for k in data[2:8] if k}
                for k in keys:
                    if k not in held:
                        held[k] = mods
                        if (mods, k) in SLOTS:
                            self.on_slot(slot_key(mods, k), True)     # gedrückt
                for k in list(held):
                    if k not in keys:
                        m = held.pop(k)
                        if (m, k) in SLOTS:
                            self.on_slot(slot_key(m, k), False)       # losgelassen
        finally:
            os.close(fd)
