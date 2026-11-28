# SPDX-License-Identifier: GPL-3.0-or-later
"""Audio-Pegel der Systemausgabe (PipeWire) für den Musik-Visualizer."""
from __future__ import annotations

import shutil
import subprocess
import threading

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

RATE = 16000
BLOCK = 512  # ~32 Messungen pro Sekunde


def available() -> bool:
    return np is not None and shutil.which("pw-record") is not None


class AudioMeter(threading.Thread):
    """Liest, was gerade aus den Lautsprechern kommt, und liefert Bass/Mitten/Höhen/Lautstärke (0..1)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.levels = {"bass": 0.0, "mid": 0.0, "treble": 0.0, "volume": 0.0}
        self._peak = {k: 1e-3 for k in self.levels}
        self._stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.error: str | None = None
        freqs = np.fft.rfftfreq(BLOCK, 1 / RATE) if np is not None else None
        self._bands = None if freqs is None else {
            "bass": (freqs >= 30) & (freqs < 250),
            "mid": (freqs >= 250) & (freqs < 2000),
            "treble": (freqs >= 2000) & (freqs < 7000),
        }

    def run(self):
        if not available():
            self.error = "pw-record oder numpy fehlt"
            return
        try:
            self.proc = subprocess.Popen(
                ["pw-record", "-P", "{ stream.capture.sink=true node.name=razer-manager-visualizer }",
                 "--rate", str(RATE), "--channels", "1", "--format", "s16", "--raw", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.error = str(e)
            return
        window = np.hanning(BLOCK)
        try:
            while not self._stop.is_set():
                raw = self.proc.stdout.read(BLOCK * 2)
                if not raw or len(raw) < BLOCK * 2:
                    break
                x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                spec = np.abs(np.fft.rfft(x * window))
                vals = {k: float(spec[m].mean()) for k, m in self._bands.items()}
                vals["volume"] = float(np.sqrt((x ** 2).mean()))
                for k, v in vals.items():
                    # Automatische Aussteuerung: langsam abfallender Spitzenwert
                    self._peak[k] = max(v, self._peak[k] * 0.995, 1e-3)
                    target = min(1.0, v / self._peak[k])
                    old = self.levels[k]
                    # schnell hoch, langsamer runter
                    self.levels[k] = target if target > old else old * 0.85 + target * 0.15
        finally:
            self._kill()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(1)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def stop(self):
        self._stop.set()
        self._kill()
