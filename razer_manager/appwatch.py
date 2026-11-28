# SPDX-License-Identifier: GPL-3.0-or-later
"""Erkennt das aktive Fenster unter KDE Plasma (X11 und Wayland) über ein kleines KWin-Skript."""
from __future__ import annotations

import os

from PyQt6.QtCore import QObject, pyqtClassInfo, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusAbstractAdaptor, QDBusConnection, QDBusInterface

from .settings import CONFIG_DIR

SERVICE = f"org.razermanager.Window.u{os.getuid()}"
PLUGIN = "razer-manager-activewindow"
SCRIPT = """
function report(w) {
    if (!w) return;
    callDBus("%s", "/Window", "org.razermanager.Window", "activated",
             String(w.resourceClass || ""), String(w.caption || ""));
}
workspace.windowActivated.connect(report);
report(workspace.activeWindow);
""" % SERVICE


@pyqtClassInfo("D-Bus Interface", "org.razermanager.Window")
class _Adaptor(QDBusAbstractAdaptor):
    def __init__(self, parent: "AppWatcher"):
        super().__init__(parent)
        self._w = parent

    @pyqtSlot(str, str)
    def activated(self, app: str, caption: str):
        self._w.windowActivated.emit(app, caption)


class AppWatcher(QObject):
    windowActivated = pyqtSignal(str, str)   # resourceClass, Fenstertitel

    def __init__(self):
        super().__init__()
        self._adaptor = _Adaptor(self)
        self.running = False
        self.error = ""

    def start(self) -> bool:
        bus = QDBusConnection.sessionBus()
        if not bus.registerService(SERVICE) or not bus.registerObject("/Window", self):
            self.error = "DBus-Dienst konnte nicht angemeldet werden"
            return False
        path = os.path.join(CONFIG_DIR, "kwin-activewindow.js")
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(path, "w") as f:
            f.write(SCRIPT)
        ks = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if not ks.isValid():
            self.error = "KWin nicht gefunden (nur unter KDE Plasma verfügbar)"
            return False
        ks.call("unloadScript", PLUGIN)
        reply = ks.call("loadScript", path, PLUGIN)
        if reply.errorMessage():
            self.error = reply.errorMessage()
            return False
        ks.call("start")
        self.running = True
        return True

    def stop(self):
        if not self.running:
            return
        bus = QDBusConnection.sessionBus()
        QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus).call("unloadScript", PLUGIN)
        bus.unregisterObject("/Window")
        bus.unregisterService(SERVICE)
        self.running = False
