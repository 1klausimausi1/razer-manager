# SPDX-License-Identifier: GPL-3.0-or-later
"""Software-Lichteffekte: Das Programm berechnet jedes Bild selbst und schickt es an die LEDs.

Laufen nur, solange der Razer Manager läuft (auch im Hintergrund / Tray).
Die Engine kann auch die Hardware-Effekte nachbilden – nötig, wenn ein Overlay
(DPI-Stufenfarbe, Sniper, Aufblitzen) über einem Hardware-Effekt liegen soll.
"""
from __future__ import annotations

import colorsys
import math
import random
import threading
import time

from .device import RazerError, RazerMouse

SOFT_EFFECTS = ["Atmen", "Atmen (2 Farben)", "Reaktiv", "Regenbogen-Welle", "Sternenhimmel", "Lauflicht", "Musik",
                "Ambilight"]
FPS = 30


def _scale(c, f):
    return (c[0] * f, c[1] * f, c[2] * f)


def _mix(a, b, f):
    return tuple(a[i] + (b[i] - a[i]) * f for i in range(3))


def _hsv(h, v=1.0):
    return tuple(255 * x for x in colorsys.hsv_to_rgb(h % 1.0, 1, v))


class EffectEngine(threading.Thread):
    """Rendert einen Effekt mit ~30 Bildern pro Sekunde.

    cfg: {"effect", "color1", "color2", "speed", "brightness", "zones", "direction"}
    effect kann ein Software-Effekt oder ein nachgebildeter Hardware-Effekt sein.
    overlay: optionale Funktion (frame, t) -> frame für Stufenfarben/Sniper/Aufblitzen.
    """

    def __init__(self, mouse: RazerMouse, cfg: dict, overlay=None, ambilight=None):
        super().__init__(daemon=True)
        self.ambilight = ambilight
        self.mouse = mouse
        self.cfg = dict(cfg)
        self.overlay = overlay
        self.error: str | None = None
        self._stop = threading.Event()
        self._click_t = -10.0
        n = mouse.model.led_count
        self._stars = [0.0] * n
        self._star_col = [(0, 0, 0)] * n
        self.audio = None
        if self.cfg.get("effect") == "Musik":
            from .audio import AudioMeter
            self.audio = AudioMeter()

    def update(self, cfg: dict):
        """Farben/Tempo/Helligkeit live ändern."""
        self.cfg.update(cfg)

    def click(self):
        self._click_t = time.monotonic()

    def stop(self):
        self._stop.set()
        if self.audio:
            self.audio.stop()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(1.0)

    # --- Positionen der LEDs -------------------------------------------------
    def _positions(self):
        """0..1 für jede LED: Leiste von links vorne nach rechts, Logo mittig, Rad vorne."""
        m = self.mouse.model
        pos = [0.5] * m.led_count
        strip = m.led_zones.get(0x0A, [])
        for k, i in enumerate(strip):
            pos[i] = k / max(1, len(strip) - 1)
        for i in m.led_zones.get(0x01, []):
            pos[i] = 0.0
        return pos

    def base_frame(self, t: float) -> list[tuple]:
        c = self.cfg
        eff = c.get("effect", "Atmen")
        c1, c2 = tuple(c.get("color1", (0, 255, 0))), tuple(c.get("color2", (0, 0, 255)))
        speed = max(1, min(10, int(c.get("speed", 5))))
        model = self.mouse.model
        n = model.led_count
        pos = self._positions()
        out = [(0, 0, 0)] * n
        strip = model.led_zones.get(0x0A, list(range(n)))

        # --- nachgebildete Hardware-Effekte ---
        if eff == "Aus":
            pass
        elif eff == "Statisch":
            out = [c1] * n
        elif eff in ("Spektrum", "Welle"):
            # gleiches Tempo wie der Hardware-Effekt (Firmware-Wert 0x28 = Tempo 5)
            f = 0x28 / RazerMouse.speed_byte(speed)
            if eff == "Spektrum":
                out = [_hsv(t * f / 12.0)] * n
            else:
                d = 1 if c.get("direction", 1) == 1 else -1
                out = [_hsv(d * p * 0.8 - t * f / 4.0) for p in pos]
        # --- Software-Effekte ---
        elif eff in ("Atmen", "Atmen (2 Farben)"):
            period = 8.0 - 0.6 * speed
            v = (1 - math.cos(2 * math.pi * t / period)) / 2
            col = c1 if eff == "Atmen" or int(t / period) % 2 == 0 else c2
            out = [_scale(col, v)] * n
        elif eff == "Reaktiv":
            dur = 1.6 - 0.12 * speed
            age = time.monotonic() - self._click_t
            f = max(0.0, 1 - age / dur) if age >= 0 else 0.0
            out = [_mix(_scale(c2, 0.12), c1, f ** 1.5)] * n
        elif eff == "Regenbogen-Welle":
            shift = t * speed * 0.06
            out = [_hsv(p * 0.8 + shift) for p in pos]
        elif eff == "Sternenhimmel":
            chance = 0.01 + speed * 0.006
            decay = 0.90 + (10 - speed) * 0.008
            for i in range(n):
                if self._stars[i] < 0.05 and random.random() < chance:
                    self._stars[i] = 1.0
                    self._star_col[i] = c1 if random.random() < 0.5 else c2
                else:
                    self._stars[i] *= decay
                out[i] = _scale(self._star_col[i], self._stars[i])
        elif eff == "Lauflicht":
            head = (t * speed * 1.5) % len(strip)
            for k, i in enumerate(strip):
                d = (head - k) % len(strip)
                out[i] = _mix(_scale(c2, 0.08), c1, max(0.0, 1 - d / 4.0))
            glow = 0.3 + 0.2 * math.sin(t * 2)
            for z in (0x01, 0x04):
                for i in model.led_zones.get(z, []):
                    out[i] = _scale(c1, glow)
        elif eff == "Ambilight":
            cols = self.ambilight.led_colors(model) if self.ambilight else None
            if cols is None:          # wartet auf Freigabe: sanft weiß pulsieren
                v = 0.15 + 0.15 * math.sin(t * 3)
                out = [(255 * v, 255 * v, 255 * v)] * n
            else:
                out = cols
        elif eff == "Musik":
            lv = self.audio.levels if self.audio else {"bass": 0, "mid": 0, "treble": 0, "volume": 0}
            # Leiste: Pegel wächst von beiden vorderen Enden nach hinten, Farbe c1 -> c2
            half = (len(strip) + 1) // 2
            level = lv["volume"] * (0.6 + 0.4 * (speed / 10)) * half * 1.15
            for k, i in enumerate(strip):
                dist = min(k, len(strip) - 1 - k)       # 0 = vorne, half-1 = hinten
                fill = max(0.0, min(1.0, level - dist))
                out[i] = _scale(_mix(c1, c2, dist / max(1, half - 1)), fill)
            for i in model.led_zones.get(0x04, []):    # Logo: Bass
                out[i] = _scale(c2, lv["bass"])
            for i in model.led_zones.get(0x01, []):    # Mausrad: Höhen
                out[i] = _scale(c1, lv["treble"])
        return out

    def frame(self, t: float) -> list[tuple]:
        c = self.cfg
        n = self.mouse.model.led_count
        out = self.base_frame(t)
        zones = c.get("zones")
        bright = max(0, min(100, int(c.get("brightness", 100)))) / 100
        allowed = set(range(n)) if zones is None else {
            i for z in zones for i in self.mouse.model.led_zones.get(int(z), [])}
        out = [_scale(col, bright) if i in allowed else (0, 0, 0) for i, col in enumerate(out)]
        if self.overlay:
            out = self.overlay(out, t)
        return out

    def run(self):
        if self.audio:
            self.audio.start()
        t0 = time.monotonic()
        last_enable = 0.0
        try:
            while not self._stop.is_set():
                start = time.monotonic()
                self.mouse.set_custom_frame(self.frame(start - t0))
                # Modus regelmäßig neu aktivieren (z. B. nach Standby oder Neu-Einstecken)
                if start - last_enable > 2.0:
                    self.mouse.enable_custom_frame()
                    last_enable = start
                self._stop.wait(max(0.0, 1 / FPS - (time.monotonic() - start)))
        except (RazerError, OSError) as e:
            self.error = str(e)
        finally:
            if self.audio:
                self.audio.stop()
