# SPDX-License-Identifier: GPL-3.0-or-later
"""Klick-Statistik: liest die normalen Maus-Reports mit (Klicks, Mausrad, Strecke)."""
from __future__ import annotations

import datetime
import json
import math
import os
import select
import struct
import threading
import time

from .settings import CONFIG_DIR

STATS_FILE = os.path.join(CONFIG_DIR, "stats.json")
BUTTON_NAMES = ["Links", "Rechts", "Mitte", "Zurück", "Vorwärts"]


def _today() -> str:
    return datetime.date.today().isoformat()


CHATTER_MS = 25   # Loslassen -> erneutes Drücken schneller als das schafft kein Mensch: Schalter prellt


def _empty_day() -> dict:
    return {"clicks": {n: 0 for n in BUTTON_NAMES}, "wheel": 0, "tilt": 0, "distance_m": 0.0, "dpi_changes": 0,
            "chatter": {n: 0 for n in BUTTON_NAMES[:3]}}


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.days: dict[str, dict] = {}
        try:
            with open(STATS_FILE) as f:
                self.days = json.load(f).get("days", {})
        except (OSError, ValueError):
            pass

    def day(self, date: str | None = None) -> dict:
        d = self.days.setdefault(date or _today(), _empty_day())
        for k, v in _empty_day().items():
            d.setdefault(k, v)
        for n in BUTTON_NAMES[:3]:
            d["chatter"].setdefault(n, 0)
        return d

    def save(self):
        with self.lock:
            data = json.dumps({"days": self.days}, indent=1)
        from .settings import secure_write
        secure_write(STATS_FILE, data)

    def reset(self):
        with self.lock:
            self.days = {}
        self.save()

    def totals(self) -> dict:
        t = _empty_day()
        with self.lock:
            for d in self.days.values():
                for n in BUTTON_NAMES:
                    t["clicks"][n] += d.get("clicks", {}).get(n, 0)
                for k in ("wheel", "tilt", "distance_m", "dpi_changes"):
                    t[k] += d.get(k, 0)
                for n in BUTTON_NAMES[:3]:
                    t["chatter"][n] += d.get("chatter", {}).get(n, 0)
        return t


class MouseReader(threading.Thread):
    """Liest /dev/hidrawX der Maus (Interface 0): Tasten-Bits, Neigen, Mausrad, X/Y-Bewegung."""

    def __init__(self, path: str, stats: Stats | None, on_click=None, on_chatter=None):
        super().__init__(daemon=True)
        self.path, self.stats, self.on_click, self.on_chatter = path, stats, on_click, on_chatter
        self.dpi = 800
        self.last_activity = time.monotonic()   # für den Maus-Wiggler
        self.tap = None                         # Aufnahme: tap(zeit, dx, dy, rad, tasten)
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return
        last = 0
        dist_counts = 0.0
        released_at = [0.0] * 5
        try:
            while not self._stop.is_set():
                r, _, _ = select.select([fd], [], [], 0.5)
                if not r:
                    if dist_counts and self.stats:
                        self._flush_distance(dist_counts)
                        dist_counts = 0.0
                    continue
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if len(data) < 8:
                    continue
                btn = data[0]
                pressed = btn & ~last
                released = last & ~btn
                last = btn
                now = time.monotonic()
                for i in range(3):                       # links, rechts, mitte
                    bit = 1 << i
                    if released & bit:
                        released_at[i] = now
                    elif pressed & bit and released_at[i] and (now - released_at[i]) * 1000 < CHATTER_MS:
                        if self.stats is not None:
                            with self.stats.lock:
                                self.stats.day()["chatter"][BUTTON_NAMES[i]] += 1
                        if self.on_chatter:
                            self.on_chatter(BUTTON_NAMES[i], (now - released_at[i]) * 1000)
                pan, wheel = struct.unpack_from("bb", data, 2)
                dx, dy = struct.unpack_from("<hh", data, 4)
                if btn or pan or wheel or abs(dx) + abs(dy) > 1:
                    self.last_activity = now
                if self.tap:
                    self.tap(now, dx, dy, wheel, btn)
                if pressed and self.on_click:
                    self.on_click()
                if self.stats is None:
                    continue
                if dx or dy:
                    dist_counts += math.hypot(dx, dy)
                if pressed or wheel or pan:
                    with self.stats.lock:
                        d = self.stats.day()
                        for i, n in enumerate(BUTTON_NAMES):
                            if pressed & (1 << i):
                                d["clicks"][n] += 1
                        d["wheel"] += abs(wheel)
                        d["tilt"] += 1 if pan else 0
                if dist_counts > 20000:
                    self._flush_distance(dist_counts)
                    dist_counts = 0.0
        finally:
            os.close(fd)

    def _flush_distance(self, counts: float):
        meters = counts / max(100, self.dpi) * 0.0254
        with self.stats.lock:
            self.stats.day()["distance_m"] += meters
