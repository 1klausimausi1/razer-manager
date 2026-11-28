# SPDX-License-Identifier: GPL-3.0-or-later
"""Erkennt neue Desktop-Benachrichtigungen (für das Blinken der Maus).

Nutzt `busctl --user monitor`, das die Notify-Aufrufe auf dem Sitzungsbus mitliest.
Gelesen werden nur Programmname und Überschrift – nichts wird gespeichert.
"""
from __future__ import annotations

import json
import shutil
import subprocess

from PyQt6.QtCore import QThread, pyqtSignal

MATCH = "type=method_call,interface=org.freedesktop.Notifications,member=Notify"


class NotifyWatcher(QThread):
    notified = pyqtSignal(str, str)     # Programmname, Überschrift

    def __init__(self):
        super().__init__()
        self.proc: subprocess.Popen | None = None
        self._stop = False

    @staticmethod
    def available() -> bool:
        return shutil.which("busctl") is not None

    def run(self):
        try:
            self.proc = subprocess.Popen(["busctl", "--user", "monitor", "--json=short", "--match", MATCH],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return
        for line in self.proc.stdout:
            if self._stop:
                break
            try:
                msg = json.loads(line)
                if msg.get("member") != "Notify":
                    continue
                data = msg.get("payload", {}).get("data", [])
                app = str(data[0]) if data else ""
                summary = str(data[3]) if len(data) > 3 else ""
                self.notified.emit(app, summary)
            except (ValueError, IndexError, AttributeError):
                continue

    def stop(self):
        self._stop = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.wait(1500)
