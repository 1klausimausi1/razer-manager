# SPDX-License-Identifier: GPL-3.0-or-later
"""Tastatur-Codes: Linux-evdev-Keycode -> HID-Usage, plus Beschriftungen (deutsches Layout).

Die Maus sendet HID-Usages, die sich auf die *Position* der Taste beziehen.
Deshalb wird beim Aufnehmen der Scancode verwendet – so kommt auf einer
QWERTZ-Tastatur auch genau die gedrückte Taste wieder heraus.
"""

MOD_BITS = {"Strg": 0x01, "Shift": 0x02, "Alt": 0x04, "Super": 0x08,
            "Strg rechts": 0x10, "Shift rechts": 0x20, "AltGr": 0x40, "Super rechts": 0x80}

# evdev keycode -> HID usage
EVDEV_TO_HID = {
    1: 0x29, 2: 0x1E, 3: 0x1F, 4: 0x20, 5: 0x21, 6: 0x22, 7: 0x23, 8: 0x24, 9: 0x25, 10: 0x26, 11: 0x27,
    12: 0x2D, 13: 0x2E, 14: 0x2A, 15: 0x2B,
    16: 0x14, 17: 0x1A, 18: 0x08, 19: 0x15, 20: 0x17, 21: 0x1C, 22: 0x18, 23: 0x0C, 24: 0x12, 25: 0x13,
    26: 0x2F, 27: 0x30, 28: 0x28, 29: 0xE0,
    30: 0x04, 31: 0x16, 32: 0x07, 33: 0x09, 34: 0x0A, 35: 0x0B, 36: 0x0D, 37: 0x0E, 38: 0x0F,
    39: 0x33, 40: 0x34, 41: 0x35, 42: 0xE1, 43: 0x32,
    44: 0x1D, 45: 0x1B, 46: 0x06, 47: 0x19, 48: 0x05, 49: 0x11, 50: 0x10,
    51: 0x36, 52: 0x37, 53: 0x38, 54: 0xE5, 55: 0x55, 56: 0xE2, 57: 0x2C, 58: 0x39,
    59: 0x3A, 60: 0x3B, 61: 0x3C, 62: 0x3D, 63: 0x3E, 64: 0x3F, 65: 0x40, 66: 0x41, 67: 0x42, 68: 0x43,
    69: 0x53, 70: 0x47, 71: 0x5F, 72: 0x60, 73: 0x61, 74: 0x56, 75: 0x5C, 76: 0x5D, 77: 0x5E, 78: 0x57,
    79: 0x59, 80: 0x5A, 81: 0x5B, 82: 0x62, 83: 0x63, 86: 0x64, 87: 0x44, 88: 0x45,
    96: 0x58, 97: 0xE4, 98: 0x54, 99: 0x46, 100: 0xE6,
    102: 0x4A, 103: 0x52, 104: 0x4B, 105: 0x50, 106: 0x4F, 107: 0x4D, 108: 0x51, 109: 0x4E,
    110: 0x49, 111: 0x4C, 119: 0x48, 125: 0xE3, 126: 0xE7, 127: 0x65,
    **{183 + i: 0x68 + i for i in range(12)},  # F13–F24
}

MODIFIER_USAGE_TO_BIT = {0xE0: 0x01, 0xE1: 0x02, 0xE2: 0x04, 0xE3: 0x08,
                         0xE4: 0x10, 0xE5: 0x20, 0xE6: 0x40, 0xE7: 0x80}

def detect_layout() -> str:
    """Tastaturlayout: 'de' (QWERTZ) oder 'us'. Einstellung > KDE > System."""
    import json
    import os
    import subprocess
    cfg = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "razer-manager")
    try:
        with open(os.path.join(cfg, "settings.json")) as f:
            pref = json.load(f).get("keyboard_layout", "auto")
        if pref in ("de", "us"):
            return pref
    except (OSError, ValueError):
        pass
    candidates = []
    try:
        with open(os.path.expanduser("~/.config/kxkbrc")) as f:
            for line in f:
                if line.startswith("LayoutList="):
                    candidates.append(line.split("=", 1)[1].strip().split(",")[0])
    except OSError:
        pass
    candidates.append(os.environ.get("XKB_DEFAULT_LAYOUT", ""))
    try:
        out = subprocess.run(["localectl", "status"], capture_output=True, text=True, timeout=2).stdout
        candidates += [l.split(":", 1)[1].strip().split(",")[0] for l in out.splitlines() if "X11 Layout" in l]
    except (OSError, subprocess.SubprocessError):
        pass
    for c in candidates:
        if c:
            return "de" if c.lower()[:2] in ("de", "at") else "us"
    return "us"


LAYOUT = detect_layout()

# HID usage -> Beschriftung (abhängig vom Tastaturlayout)
_letters_us = "abcdefghijklmnopqrstuvwxyz"
NAMES = {0x04 + i: c.upper() for i, c in enumerate(_letters_us)}
if LAYOUT == "de":
    NAMES[0x1C] = "Z"   # US "Y"-Position
    NAMES[0x1D] = "Y"   # US "Z"-Position
NAMES.update({0x1E + i: str(i + 1) for i in range(9)})
if LAYOUT == "de":
    NAMES.update({0x2D: "ß", 0x2E: "´", 0x2F: "Ü", 0x30: "+", 0x31: "#", 0x32: "#", 0x33: "Ö", 0x34: "Ä",
                  0x35: "^", 0x36: ",", 0x37: ".", 0x38: "-", 0x64: "<"})
else:
    NAMES.update({0x2D: "-", 0x2E: "=", 0x2F: "[", 0x30: "]", 0x31: "\\", 0x32: "#", 0x33: ";", 0x34: "'",
                  0x35: "`", 0x36: ",", 0x37: ".", 0x38: "/", 0x64: "\\ (ISO)"})
NAMES.update({
    0x27: "0", 0x28: "Enter", 0x29: "Esc", 0x2A: "Rücktaste", 0x2B: "Tab", 0x2C: "Leertaste",
    0x39: "Feststelltaste",
    0x46: "Druck", 0x47: "Rollen", 0x48: "Pause", 0x49: "Einfg", 0x4A: "Pos1", 0x4B: "Bild auf",
    0x4C: "Entf", 0x4D: "Ende", 0x4E: "Bild ab", 0x4F: "Pfeil rechts", 0x50: "Pfeil links",
    0x51: "Pfeil runter", 0x52: "Pfeil hoch", 0x53: "Num", 0x54: "Num /", 0x55: "Num *",
    0x56: "Num -", 0x57: "Num +", 0x58: "Num Enter", 0x62: "Num 0", 0x63: "Num ,",
    0x65: "Menü",
    0xE0: "Strg", 0xE1: "Shift", 0xE2: "Alt", 0xE3: "Super",
    0xE4: "Strg rechts", 0xE5: "Shift rechts", 0xE6: "AltGr", 0xE7: "Super rechts",
})
NAMES.update({0x3A + i: f"F{i + 1}" for i in range(12)})
NAMES.update({0x68 + i: f"F{i + 13}" for i in range(12)})
NAMES.update({0x59 + i: f"Num {i + 1}" for i in range(9)})


def key_label(usage: int) -> str:
    return NAMES.get(usage, f"Taste {usage:#04x}")


def mods_label(mods: int) -> list[str]:
    return [name for name, bit in MOD_BITS.items() if mods & bit]


def combo_label(mods: int, usage: int) -> str:
    parts = mods_label(mods)
    if usage and usage not in MODIFIER_USAGE_TO_BIT:
        parts.append(key_label(usage))
    elif usage and not parts:
        parts.append(key_label(usage))
    return "Taste: " + (" + ".join(parts) if parts else "keine")


def selectable_keys() -> list[tuple[int, str]]:
    """Alle wählbaren Tasten, sortiert für die Auswahlliste."""
    order = sorted(NAMES.keys(), key=lambda u: (u >= 0xE0, u))
    seen, out = set(), []
    for u in order:
        if u == 0x31:
            continue  # doppelt "#" (ISO-Tastaturen nutzen 0x32)
        lbl = NAMES[u]
        if (lbl, u) in seen:
            continue
        seen.add((lbl, u))
        out.append((u, lbl))
    return out
