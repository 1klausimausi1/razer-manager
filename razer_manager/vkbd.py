# SPDX-License-Identifier: GPL-3.0-or-later
"""Virtuelle Tastatur über /dev/uinput (für Makros) – reines Python, keine Zusatzpakete.

Tasten werden als Positionen (evdev-Codes) gesendet; der Desktop wendet dein Tastaturlayout an.
Die Zeichentabelle unten gilt für das deutsche Layout (QWERTZ).
"""
from __future__ import annotations

import fcntl
import os
import struct
import threading
import time

from . import keymap

EV_SYN, EV_KEY, SYN_REPORT = 0, 1, 0
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502

HID_TO_EVDEV = {hid: ev for ev, hid in keymap.EVDEV_TO_HID.items()}
HID_TO_EVDEV[0x31] = 43           # "#" (US-Backslash-Position)
KEY_LEFTSHIFT, KEY_RIGHTALT, KEY_LEFTCTRL, KEY_LEFTALT, KEY_LEFTMETA = 42, 100, 29, 56, 125

MOD_KEYS = {"strg": KEY_LEFTCTRL, "ctrl": KEY_LEFTCTRL, "shift": KEY_LEFTSHIFT, "umschalt": KEY_LEFTSHIFT,
            "alt": KEY_LEFTALT, "altgr": KEY_RIGHTALT, "super": KEY_LEFTMETA, "meta": KEY_LEFTMETA,
            "win": KEY_LEFTMETA}


def _charmap() -> dict[str, tuple[int, bool, bool]]:
    """Zeichen -> (evdev-Code, Shift, AltGr) für das erkannte Tastaturlayout (deutsch oder US)."""
    m: dict[str, tuple[int, bool, bool]] = {}
    for usage, label in keymap.NAMES.items():
        if len(label) == 1 and label.isalpha() and label.isascii():
            ev = HID_TO_EVDEV[usage]
            m[label.lower()] = (ev, False, False)
            m[label.upper()] = (ev, True, False)
    for i, ch in enumerate("1234567890"):
        m[ch] = (2 + i, False, False)
    if keymap.LAYOUT == "de":
        shifted_digits = '!"§$%&/()='
        plain = {12: "ß", 26: "ü", 27: "+", 39: "ö", 40: "ä", 43: "#", 51: ",", 52: ".", 53: "-", 86: "<"}
        shifted = {12: "?", 26: "Ü", 27: "*", 39: "Ö", 40: "Ä", 43: "'", 51: ";", 52: ":", 53: "_", 86: ">", 41: "°"}
        altgr = {16: "@", 18: "€", 8: "{", 9: "[", 10: "]", 11: "}", 12: "\\", 27: "~", 86: "|", 50: "µ", 3: "²", 4: "³"}
    else:
        shifted_digits = "!@#$%^&*()"
        plain = {12: "-", 13: "=", 26: "[", 27: "]", 39: ";", 40: "'", 41: "`", 43: "\\", 51: ",", 52: ".", 53: "/"}
        shifted = {12: "_", 13: "+", 26: "{", 27: "}", 39: ":", 40: '"', 41: "~", 43: "|", 51: "<", 52: ">", 53: "?"}
        altgr = {}
    for i, ch in enumerate(shifted_digits):
        m[ch] = (2 + i, True, False)
    for ev, ch in plain.items():
        m[ch] = (ev, False, False)
    for ev, ch in shifted.items():
        m[ch] = (ev, True, False)
    for ev, ch in altgr.items():
        m[ch] = (ev, False, True)
    m[" "] = (57, False, False)
    m["\n"] = (28, False, False)
    m["\t"] = (15, False, False)
    return m


CHARMAP = _charmap()
_LABEL_TO_EVDEV = {label.lower(): HID_TO_EVDEV[u] for u, label in keymap.NAMES.items() if u in HID_TO_EVDEV}
_LABEL_TO_EVDEV.update({"enter": 28, "eingabe": 28, "esc": 1, "tab": 15, "leertaste": 57, "space": 57,
                        "entf": 111, "del": 111, "rücktaste": 14, "backspace": 14, "pos1": 102, "home": 102,
                        "ende": 107, "end": 107, "bild auf": 104, "bild ab": 109, "einfg": 110,
                        "links": 105, "rechts": 106, "hoch": 103, "runter": 108,
                        "pfeil links": 105, "pfeil rechts": 106, "pfeil hoch": 103, "pfeil runter": 108,
                        "druck": 99, "menü": 127,
                        # englische Namen
                        "delete": 111, "insert": 110, "ins": 110, "page up": 104, "page down": 109,
                        "pgup": 104, "pgdn": 109, "left": 105, "right": 106, "up": 103, "down": 108,
                        "print": 99, "menu": 127, "caps lock": 58, "return": 28, "escape": 1})


def parse_combo(text: str) -> list[int]:
    """'Strg+Shift+T' -> [evdev-Codes]. Wirft ValueError bei unbekannten Tasten."""
    codes = []
    for part in [p.strip() for p in text.replace(" + ", "+").split("+") if p.strip()]:
        low = part.lower()
        if low in MOD_KEYS:
            codes.append(MOD_KEYS[low])
        elif low in _LABEL_TO_EVDEV:
            codes.append(_LABEL_TO_EVDEV[low])
        elif len(part) == 1 and part.lower() in CHARMAP:
            codes.append(CHARMAP[part.lower()][0])
        else:
            raise ValueError(f"Unbekannte Taste: {part}")
    if not codes:
        raise ValueError("Leere Tastenkombination")
    return codes


def parse_macro(text: str) -> list[tuple[str, object]]:
    """Makro-Text -> Schritte. Zeilen: 'Text: …', 'Taste: Strg+C', 'Pause: 200', sonst Text."""
    steps: list[tuple[str, object]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        head, _, rest = line.partition(":")
        key = head.strip().lower()
        if key in ("taste", "tasten", "key") and rest.strip():
            steps.append(("combo", parse_combo(rest.strip())))
        elif key in ("pause", "warten", "wait") and rest.strip():
            ms = int("".join(ch for ch in rest if ch.isdigit()) or "0")
            steps.append(("pause", min(ms, 60000)))
        elif key == "text" and rest:
            steps.append(("text", rest[1:] if rest.startswith(" ") else rest))
        else:
            steps.append(("text", line))
    return steps


class VirtualKeyboard:
    _instance = None
    _lock = threading.Lock()

    @classmethod
    def get(cls) -> "VirtualKeyboard":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_SYN)
        for code in range(1, 249):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        setup = struct.pack("<HHHH80sI", 0x06, 0x1532, 0xFF99, 1, b"Razer Manager Makro-Tastatur", 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.4)  # dem Desktop Zeit geben, das neue Gerät zu erkennen
        self.lock = threading.Lock()

    def _emit(self, etype, code, value):
        now = time.time()
        os.write(self.fd, struct.pack("<qqHHi", int(now), int((now % 1) * 1e6), etype, code, value))

    def _sync(self):
        self._emit(EV_SYN, SYN_REPORT, 0)

    def key(self, code: int, down: bool):
        self._emit(EV_KEY, code, 1 if down else 0)
        self._sync()

    def combo(self, codes: list[int]):
        for c in codes:
            self.key(c, True)
            time.sleep(0.01)
        for c in reversed(codes):
            self.key(c, False)
            time.sleep(0.01)

    def type_text(self, text: str) -> list[str]:
        """Tippt Text; liefert Zeichen zurück, die auf dem deutschen Layout nicht direkt tippbar sind."""
        missing = []
        for ch in text:
            spec = CHARMAP.get(ch)
            if not spec:
                missing.append(ch)
                continue
            code, shift, altgr = spec
            mods = ([KEY_LEFTSHIFT] if shift else []) + ([KEY_RIGHTALT] if altgr else [])
            for mcode in mods:
                self.key(mcode, True)
            self.key(code, True)
            self.key(code, False)
            for mcode in reversed(mods):
                self.key(mcode, False)
            time.sleep(0.004)
        return missing

    def run(self, steps: list[tuple[str, object]]) -> list[str]:
        missing: list[str] = []
        with self.lock:
            for kind, val in steps:
                if kind == "text":
                    missing += self.type_text(val)
                elif kind == "combo":
                    self.combo(val)
                elif kind == "pause":
                    time.sleep(val / 1000)
        return missing


# ---------------------------------------------------------------------------
# Virtuelle Maus (für den Maus-Wiggler)
# ---------------------------------------------------------------------------
UI_SET_RELBIT = 0x40045566
EV_REL, REL_X, REL_Y, REL_WHEEL, BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 2, 0, 1, 8, 0x110, 0x111, 0x112


class VirtualMouse:
    _instance = None
    _lock = threading.Lock()

    @classmethod
    def get(cls) -> "VirtualMouse":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_REL)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_SYN)
        for b in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):     # ohne Taste erkennt der Desktop kein Zeigegerät
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, b)
        for r in (REL_X, REL_Y, REL_WHEEL):
            fcntl.ioctl(self.fd, UI_SET_RELBIT, r)
        setup = struct.pack("<HHHH80sI", 0x06, 0x1532, 0xFF98, 1, b"Razer Manager Wiggler", 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.4)

    def _emit(self, etype, code, value):
        now = time.time()
        os.write(self.fd, struct.pack("<qqHHi", int(now), int((now % 1) * 1e6), etype, code, value))

    def move(self, dx: int, dy: int):
        if dx:
            self._emit(EV_REL, REL_X, dx)
        if dy:
            self._emit(EV_REL, REL_Y, dy)
        self._emit(EV_SYN, SYN_REPORT, 0)

    def wheel(self, v: int):
        self._emit(EV_REL, REL_WHEEL, v)
        self._emit(EV_SYN, SYN_REPORT, 0)

    def buttons(self, mask: int, previous: int):
        """Maustasten-Zustand setzen (Bit 0 links, 1 rechts, 2 Mitte)."""
        for bit, code in ((1, BTN_LEFT), (2, BTN_RIGHT), (4, BTN_MIDDLE)):
            if (mask ^ previous) & bit:
                self._emit(EV_KEY, code, 1 if mask & bit else 0)
        self._emit(EV_SYN, SYN_REPORT, 0)

    def wiggle(self):
        """1 Pixel hin und sofort zurück – unsichtbar, zählt aber als Benutzeraktivität."""
        self.move(1, 0)
        time.sleep(0.02)
        self.move(-1, 0)
