# SPDX-License-Identifier: GPL-3.0-or-later
"""Maus-Wiggler: Bewegungsmuster und aufgenommene Mausbewegungen über eine virtuelle Maus abspielen.

Ein Ereignis ist [Zeit in ms, dx, dy, Mausrad, Tasten-Bitmaske].
"""
from __future__ import annotations

import json
import math
import os
import threading
import time

from .settings import CONFIG_DIR, secure_write

RECORDING_FILE = os.path.join(CONFIG_DIR, "wiggler-aufnahme.json")
MODES = {"invisible": "Unsichtbar (1 Pixel hin und zurück)", "circle": "Kreis", "zigzag": "Zickzack",
         "recording": "Eigene Aufnahme abspielen"}
BIN_MS = 10   # Aufnahme in 10-ms-Schritte zusammenfassen


def pattern(mode: str, size: int = 40) -> list[list[int]]:
    """Bewegungsmuster, das am Ende wieder am Ausgangspunkt ankommt."""
    if mode == "invisible":
        return [[0, 1, 0, 0, 0], [20, -1, 0, 0, 0]]
    pts = []
    if mode == "circle":
        steps = 60
        pts = [(size * (math.cos(2 * math.pi * i / steps) - 1), size * math.sin(2 * math.pi * i / steps))
               for i in range(steps + 1)]
        dur = 1200
    else:  # zigzag
        seq = [(0, 0), (size, size / 3), (0, 2 * size / 3), (size, size), (0, 0)]
        per = 20
        for (x0, y0), (x1, y1) in zip(seq, seq[1:]):
            pts += [(x0 + (x1 - x0) * k / per, y0 + (y1 - y0) * k / per) for k in range(per)]
        pts.append(seq[-1])
        dur = 1200
    events, fx, fy = [], 0.0, 0.0
    for i in range(1, len(pts)):
        tx, ty = pts[i]
        dx, dy = round(tx - fx), round(ty - fy)
        fx += dx; fy += dy
        if dx or dy:
            events.append([int(dur * i / (len(pts) - 1)), dx, dy, 0, 0])
    return events


class Recorder:
    """Sammelt die Maus-Reports (über MouseReader.tap) in 10-ms-Schritten."""

    def __init__(self, with_clicks: bool, with_wheel: bool):
        self.with_clicks, self.with_wheel = with_clicks, with_wheel
        self.events: list[list[int]] = []
        self.t0: float | None = None
        self._bin = None
        self.lock = threading.Lock()

    def feed(self, now: float, dx: int, dy: int, wheel: int, btn: int):
        with self.lock:
            if self.t0 is None:
                self.t0 = now
            t = int((now - self.t0) * 1000) // BIN_MS * BIN_MS
            btn = btn & 0x07 if self.with_clicks else 0
            wheel = wheel if self.with_wheel else 0
            b = self._bin
            if b and b[0] == t and b[4] == btn:
                b[1] += dx; b[2] += dy; b[3] += wheel
            else:
                self._bin = [t, dx, dy, wheel, btn]
                self.events.append(self._bin)

    def finish(self, trim_end_ms: int = 0) -> list[list[int]]:
        with self.lock:
            ev = list(self.events)
            if trim_end_ms and ev:
                end = ev[-1][0] - trim_end_ms
                ev = [e for e in ev if e[0] <= end]
            # unnötige Leer-Schritte ohne Tastenänderung entfernen
            out, last_btn = [], 0
            for e in ev:
                if e[1] or e[2] or e[3] or e[4] != last_btn:
                    out.append(list(e)); last_btn = e[4]
            if out and out[-1][4]:
                out.append([out[-1][0] + BIN_MS, 0, 0, 0, 0])   # am Ende alle Tasten loslassen
            return out


def save_recording(events: list[list[int]]):
    secure_write(RECORDING_FILE, json.dumps({"version": 1, "events": events}))


def load_recording() -> list[list[int]]:
    try:
        with open(RECORDING_FILE) as f:
            return json.load(f).get("events", [])
    except (OSError, ValueError):
        return []


def describe_recording(events: list[list[int]]) -> str:
    if not events:
        return "Noch keine Aufnahme."
    secs = events[-1][0] / 1000
    clicks = sum(1 for a, b in zip([[0, 0, 0, 0, 0]] + events, events) if b[4] & ~a[4])
    wheel = sum(abs(e[3]) for e in events)
    from .i18n import language
    num = f"{secs:.1f}" if language() == "en" else f"{secs:.1f}".replace(".", ",")
    return (f"Aufnahme: {num} s, {len(events)} Bewegungsschritte"
            + (f", {clicks} Klicks" if clicks else "") + (f", {wheel} Mausrad-Rasten" if wheel else ""))


class Player(threading.Thread):
    """Spielt Ereignisse ab; bricht ab, sobald die echte Maus benutzt wird (abort() -> True)."""

    def __init__(self, events: list[list[int]], abort=None, speed: float = 1.0):
        super().__init__(daemon=True)
        self.events, self.abort, self.speed = events, abort, max(0.1, speed)
        self.aborted = False
        self.error: str | None = None

    def run(self):
        from .vkbd import VirtualMouse
        btn = 0
        try:
            vm = VirtualMouse.get()
            t0 = time.monotonic()
            for t, dx, dy, wheel, b in self.events:
                wait = t0 + t / 1000 / self.speed - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                if self.abort and self.abort():
                    self.aborted = True
                    break
                if dx or dy:
                    vm.move(dx, dy)
                if wheel:
                    vm.wheel(wheel)
                if b != btn:
                    vm.buttons(b, btn); btn = b
        except OSError as e:
            self.error = str(e)
        finally:
            if btn:
                try:
                    from .vkbd import VirtualMouse
                    VirtualMouse.get().buttons(0, btn)   # nie mit gedrückter Taste aufhören
                except OSError:
                    pass
