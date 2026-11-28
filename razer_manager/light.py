# SPDX-License-Identifier: GPL-3.0-or-later
"""Zentrale Lichtsteuerung: Grundeffekt (Hardware oder Software) plus Overlays.

Overlays: DPI-Stufenfarbe am Mausrad, kurzes Aufblitzen der Leiste beim Stufenwechsel,
Sniper-Farbe solange die Sniper-Taste gedrückt ist, Licht aus bei Bildschirmsperre.
Braucht ein Overlay einen Hardware-Effekt als Hintergrund, wird dieser per Software nachgebildet.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QObject, QTimer

from .device import RazerError, RazerMouse
from .effects import EffectEngine, _mix

FLASH_SECONDS = 1.2


class LightController(QObject):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.mouse: RazerMouse | None = None
        self.engine: EffectEngine | None = None
        self.custom_active = False      # LEDs zeigen gerade Software-Bilder statt Hardware-Effekt
        self.blackout = False
        self.sniper = False
        self.wheel_color = None
        self.flash_color = None
        self.flash_until = 0.0
        self.override: dict | None = None   # Licht pro Programm (Automatik)
        self.ambi = None                     # Bildschirmaufnahme für Ambilight
        self.blink_color = None
        self.blink_until = 0.0
        self.blink_start = 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.refresh)

    # --- Zustand ----------------------------------------------------------------
    def set_mouse(self, mouse: RazerMouse | None):
        self._stop_engine()
        self.mouse = mouse
        self.custom_active = False
        if mouse:
            self.refresh()

    @property
    def stage_cfg(self) -> dict:
        return self.cfg["stage_colors"]

    def _base_cfg(self) -> dict:
        if self.override:
            base = {"color1": [0, 255, 0], "color2": [0, 0, 255], "speed": 5, "direction": 1, "zones": None,
                    "brightness": self.cfg["software_light"].get("brightness", 100)}
            base.update(self.override)
            return base
        if self.cfg["light_mode"] == "software":
            return dict(self.cfg["software_light"])
        hw = self.cfg["hardware_light"]
        return {"effect": hw["effect"], "color1": hw["color"], "direction": hw.get("direction", 1),
                "brightness": hw.get("brightness", 70), "zones": None, "speed": hw.get("speed", 5)}

    def needs_engine(self) -> bool:
        now = time.monotonic()
        return (self.cfg["light_mode"] == "software" or self.wheel_color is not None or self.sniper
                or self.override is not None or now < self.flash_until or now < self.blink_until)

    # --- Ereignisse ---------------------------------------------------------------
    def on_stage(self, stage: int | None, sniper: bool):
        """Aufruf bei jedem DPI-Wechsel: stage = 1..5 oder None, sniper = Sniper-Taste gedrückt."""
        sc = self.stage_cfg
        mode = sc.get("mode", "off")
        colors = sc.get("colors", [])
        self.sniper = bool(sniper and sc.get("sniper"))
        if stage and 1 <= stage <= len(colors):
            col = tuple(colors[stage - 1])
            self.wheel_color = col if mode in ("wheel", "both") else None
            if mode in ("flash", "both"):
                self.flash_color = col
                self.flash_until = time.monotonic() + FLASH_SECONDS
                self._timer.start(int(FLASH_SECONDS * 1000) + 50)
        elif mode not in ("wheel", "both"):
            self.wheel_color = None
        self.refresh()

    def set_initial_stage(self, stage: int | None):
        mode = self.stage_cfg.get("mode", "off")
        colors = self.stage_cfg.get("colors", [])
        self.wheel_color = (tuple(colors[stage - 1]) if mode in ("wheel", "both") and stage
                            and stage <= len(colors) else None)

    def set_override(self, light: dict | None):
        """Lichteffekt eines Programms (Automatik) – None = normale Einstellung."""
        if light != self.override:
            self.override = dict(light) if light else None
            self.refresh()

    def blink(self, color, times: int = 3):
        """Kurzes Blinken, z. B. bei einer neuen Benachrichtigung."""
        self.blink_color = tuple(color)
        self.blink_start = time.monotonic()
        self.blink_until = self.blink_start + 0.5 * times
        self._timer.start(int(500 * times) + 50)
        self.refresh()

    def set_blackout(self, on: bool):
        self.blackout = on
        self.refresh()

    def click(self):
        if self.engine:
            self.engine.click()

    def update_live(self, soft_cfg: dict):
        if self.engine and self.engine.is_alive() and self.engine.cfg.get("effect") == soft_cfg.get("effect"):
            self.engine.update(soft_cfg)

    # --- Anwenden -----------------------------------------------------------------
    @property
    def paused(self) -> bool:
        """Ein Programm steuert die Beleuchtung selbst -> der Razer Manager fasst das Licht nicht an."""
        return bool(self.override and self.override.get("effect") == "__program__")

    def refresh(self):
        if not self.mouse:
            return
        if self.paused:
            self._stop_engine()
            self.custom_active = True   # beim Fortsetzen unseren Zustand neu setzen
            return
        try:
            if self.blackout:
                self._stop_engine()
                self.mouse.black_frame()
                self.custom_active = True
                return
            if self.needs_engine():
                cfg = self._base_cfg()
                self._ensure_ambilight(cfg.get("effect") == "Ambilight")
                e = self.engine
                if e and e.is_alive() and e.cfg.get("effect") == cfg.get("effect"):
                    e.update(cfg)
                else:
                    self._stop_engine()
                    self.engine = EffectEngine(self.mouse, cfg, overlay=self._overlay, ambilight=self.ambi)
                    self.engine.start()
                self.custom_active = True
            else:
                self._stop_engine()
                self._ensure_ambilight(False)
                if self.custom_active:
                    self.restore_hardware(store=False)
        except (RazerError, OSError):
            pass

    def _ensure_ambilight(self, want: bool):
        if want and (self.ambi is None or not self.ambi.is_alive()):
            from .ambilight import AmbilightCapture
            self.ambi = AmbilightCapture(self.cfg.get("ambilight_token", ""))
            self.ambi.start()
        elif not want and self.ambi is not None:
            self.ambi.stop()
            self.ambi = None

    def restore_hardware(self, store: bool = False):
        hw = self.cfg["hardware_light"]
        for z in self.mouse.model.zones:
            self.mouse.set_effect(z, hw["effect"], tuple(hw["color"]), direction=hw.get("direction", 1),
                                  store=store, speed=hw.get("speed", 5))
        self.custom_active = False

    def engine_failed(self) -> bool:
        return bool(self.engine and not self.engine.is_alive() and self.engine.error)

    def stop_engine(self):
        self._stop_engine()

    def _stop_engine(self):
        if self.engine:
            self.engine.stop()
            self.engine = None

    def shutdown(self):
        """Beim Beenden: Software-Bilder stoppen, gespeicherten Hardware-Effekt wieder zeigen."""
        self._stop_engine()
        self._ensure_ambilight(False)
        if self.mouse and self.custom_active:
            try:
                self.restore_hardware(store=False)
            except (RazerError, OSError):
                pass

    # --- Overlay --------------------------------------------------------------------
    def _overlay(self, frame: list, t: float) -> list:
        m = self.mouse.model
        out = list(frame)
        sc = self.stage_cfg
        if self.sniper:
            col = tuple(sc.get("sniper_color", (255, 0, 0)))
            return [col] * len(out)
        now = time.monotonic()
        if now < self.blink_until and self.blink_color:
            phase = ((now - self.blink_start) % 0.5) / 0.5
            if phase < 0.5:                      # an/aus im Halbsekundentakt
                return [self.blink_color] * len(out)
        if now < self.flash_until and self.flash_color:
            f = (self.flash_until - now) / FLASH_SECONDS
            for i in m.led_zones.get(0x0A, []):
                out[i] = _mix(out[i], self.flash_color, min(1.0, f * 1.5))
        if self.wheel_color is not None:
            for i in m.led_zones.get(0x01, []):
                out[i] = self.wheel_color
        return out
