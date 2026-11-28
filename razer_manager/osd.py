# SPDX-License-Identifier: GPL-3.0-or-later
"""Kurze Einblendung auf dem Bildschirm – das KDE-OSD (wie bei der Lautstärke)."""
from PyQt6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage


def show(text: str, icon: str = "input-mouse") -> bool:
    """True, wenn das KDE-OSD die Meldung angezeigt hat (sonst nutzt die GUI die Tray-Meldung)."""
    osd = QDBusInterface("org.kde.plasmashell", "/org/kde/osdService", "org.kde.osdService",
                         QDBusConnection.sessionBus())
    if not osd.isValid():
        return False
    return osd.call("showText", icon, text).type() != QDBusMessage.MessageType.ErrorMessage
