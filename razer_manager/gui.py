# SPDX-License-Identifier: GPL-3.0-or-later
"""Grafische Oberfläche (PyQt6) für den Razer Manager."""
from __future__ import annotations

import datetime
import json
import os
import select
import sys

import threading
import time

from PyQt6.QtCore import QThread, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusConnection
from PyQt6.QtGui import QColor, QFont, QIcon
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from .i18n_qt import (  # übersetzende Qt-Bausteine (Deutsch/English)
    QAction, QActionGroup, QStatusBar, QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton, QRadioButton, QSlider, QSpinBox, QStackedWidget, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QInputDialog, QScrollArea, QLineEdit, QPlainTextEdit, QProgressBar,
)

from . import actions, i18n, keymap, osd, settings
from .i18n import tr
from .device import (
    ACT_DISABLED, ACT_DPI, ACT_KEY, ACT_MEDIA, ACT_MOUSE, ACT_PROFILE, ACT_SCROLLMODE,
    ACT_TURBO_MOUSE, DPI_OPS, MEDIA_KEYS, MOUSE_BUTTONS, Action, DpiStages, RazerError,
    RazerMouse, find_devices, parse_event,
)
from . import ambilight, audio
from .appwatch import AppWatcher
from . import wiggler
from .effects import SOFT_EFFECTS
from . import polltest
from .light import LightController
from .notifywatch import NotifyWatcher
from .stats import BUTTON_NAMES, MouseReader, Stats
from .settings import CONFIG_DIR

INSTANCE_NAME = f"razer-manager-{os.getuid()}"
HW_EFFECTS = RazerMouse.EFFECTS


def describe(action: Action) -> str:
    return action.describe(keyname=keymap.combo_label)


# ---------------------------------------------------------------------------
# Hintergrund-Thread: Meldungen der Maus (DPI-Taste, Scrollmodus)
# ---------------------------------------------------------------------------

class EventThread(QThread):
    event = pyqtSignal(str, object)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._stop = False

    def run(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return
        last_dpi = -9.0
        try:
            while not self._stop:
                r, _, _ = select.select([fd], [], [], 0.3)
                if not r:
                    continue
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                ev = parse_event(data)
                if not ev:
                    continue
                now = time.monotonic()
                if ev[0] == "dpi":
                    last_dpi = now
                elif ev[0] == "free_spin" and now - last_dpi < 0.3:
                    # DPI-Meldung + Scrollrad-Meldung direkt hintereinander = Profilwechsel per Profiltaste
                    self.event.emit("profile_switch", None)
                    continue
                self.event.emit(*ev)
        finally:
            os.close(fd)

    def stop(self):
        self._stop = True
        self.wait(1000)


# ---------------------------------------------------------------------------
# Tastenaufnahme
# ---------------------------------------------------------------------------

class KeyCaptureDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Taste aufnehmen")
        self.result_combo: tuple[int, int] | None = None
        self._held_mods: dict[int, int] = {}
        self._mod_only = True
        lay = QVBoxLayout(self)
        lbl = QLabel("Drücke jetzt die gewünschte Taste oder Tastenkombination\n(z. B. Strg + C) auf deiner Tastatur.")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setMinimumWidth(380)
        lay.addWidget(lbl)
        cancel = QPushButton("Abbrechen")
        cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cancel.clicked.connect(self.reject)
        lay.addWidget(cancel)

    def showEvent(self, e):
        super().showEvent(e)
        self.grabKeyboard()

    def done(self, r):
        self.releaseKeyboard()
        super().done(r)

    def focusNextPrevChild(self, nxt):
        return False  # Tab soll aufgenommen werden

    def _usage(self, e) -> int | None:
        return keymap.EVDEV_TO_HID.get(e.nativeScanCode() - 8)

    def keyPressEvent(self, e):
        if e.isAutoRepeat():
            return
        u = self._usage(e)
        if u is None:
            return
        if u in keymap.MODIFIER_USAGE_TO_BIT:
            self._held_mods[u] = keymap.MODIFIER_USAGE_TO_BIT[u]
            return
        mods = 0
        for b in self._held_mods.values():
            mods |= b
        self.result_combo = (mods, u)
        self.accept()

    def keyReleaseEvent(self, e):
        if e.isAutoRepeat():
            return
        u = self._usage(e)
        if u in self._held_mods:
            # Nur ein Modifier gedrückt und losgelassen -> Modifier allein belegen
            self.result_combo = (self._held_mods[u], u)
            self.accept()


# ---------------------------------------------------------------------------
# Editor für eine Tastenbelegung
# ---------------------------------------------------------------------------

class PcActionWidget(QWidget):
    """Eingabe einer PC-Aktion (Programm, KDE-Aktion, Screenshot, Sperren, Makro)."""

    def __init__(self):
        super().__init__()
        pv = QVBoxLayout(self); pv.setContentsMargins(0, 0, 0, 0)
        self.pc_type = QComboBox()
        for key, label in actions.ACTION_TYPES.items():
            self.pc_type.addItem(label, key)
        pv.addWidget(self.pc_type)
        self.pc_stack = QStackedWidget()
        pv.addWidget(self.pc_stack)
        # Programm starten
        lw = QWidget(); ll = QVBoxLayout(lw); ll.setContentsMargins(0, 0, 0, 0)
        self.pc_cmd = QLineEdit(); self.pc_cmd.setPlaceholderText("Befehl, z. B. firefox oder dolphin ~/Dokumente")
        self.pc_cmd_name = ""
        self.pc_cmd.textEdited.connect(lambda _t: setattr(self, "pc_cmd_name", ""))
        pick = QPushButton("Programm aus dem Startmenü wählen …"); pick.clicked.connect(self._pick_app)
        ll.addWidget(self.pc_cmd); ll.addWidget(pick)
        self.pc_stack.addWidget(lw)
        # KWin
        self.pc_kwin = QComboBox()
        for key, label in actions.KWIN_ACTIONS.items():
            self.pc_kwin.addItem(label, key)
        kw = QWidget(); kl = QVBoxLayout(kw); kl.setContentsMargins(0, 0, 0, 0)
        kl.addWidget(self.pc_kwin); kl.addStretch()
        self.pc_stack.addWidget(kw)
        # Screenshot
        self.pc_shot = QComboBox()
        for key, (label, _cmd) in actions.SCREENSHOT.items():
            self.pc_shot.addItem(label, key)
        sw = QWidget(); sl = QVBoxLayout(sw); sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.pc_shot); sl.addStretch()
        self.pc_stack.addWidget(sw)
        # Sperren
        lk = QLabel("Sperrt den Bildschirm (wie Super+L)."); lk.setWordWrap(True)
        self.pc_stack.addWidget(lk)
        # Makro
        mw = QWidget(); ml = QVBoxLayout(mw); ml.setContentsMargins(0, 0, 0, 0)
        self.pc_macro = QPlainTextEdit()
        self.pc_macro.setPlaceholderText("Eine Zeile pro Schritt, z. B.:\n"
                                         "Mit freundlichen Grüßen\n"
                                         "Taste: Enter\n"
                                         "Pause: 200\n"
                                         "Taste: Strg+V")
        self.pc_macro.setMinimumHeight(80)
        ml.addWidget(self.pc_macro)
        mh = QLabel("Zeilen ohne Vorsatz werden getippt. „Taste:“ drückt eine Kombination "
                    "(Strg, Shift, Alt, AltGr, Super, Enter, Tab, Esc, Entf, F1 …), „Pause:“ wartet in ms.")
        mh.setWordWrap(True); mh.setStyleSheet("color: gray")
        ml.addWidget(mh)
        test = QPushButton("▶ In 3 Sekunden testen (vorher in ein Textfeld klicken)")
        test.clicked.connect(self._test_macro)
        ml.addWidget(test)
        self.pc_stack.addWidget(mw)
        self.pc_type.currentIndexChanged.connect(self.pc_stack.setCurrentIndex)

    def _pick_app(self):
        apps = actions.desktop_apps()
        if not apps:
            return
        name, ok = QInputDialog.getItem(self, "Programm wählen", "Programm:", [a[0] for a in apps], 0, False)
        if ok:
            self.pc_cmd.setText(dict(apps)[name])
            self.pc_cmd_name = name

    def _test_macro(self):
        d = self.get()
        if not d or d["type"] != "macro":
            return
        try:
            from .vkbd import parse_macro
            parse_macro(d["macro"])
        except ValueError as e:
            QMessageBox.warning(self, "Makro", str(e))
            return
        QTimer.singleShot(3000, lambda: threading.Thread(target=actions.run_action, args=(d,), daemon=True).start())

    @staticmethod
    def _sel(combo, data):
        i = combo.findData(data)
        if i >= 0:
            combo.setCurrentIndex(i)

    def set(self, d: dict | None):
        d = d or {"type": "launch"}
        self.pc_type.setCurrentIndex(max(0, self.pc_type.findData(d.get("type", "launch"))))
        self.pc_cmd.setText(d.get("command", "")); self.pc_cmd_name = d.get("name", "") if d.get("type") == "launch" else ""
        self._sel(self.pc_kwin, d.get("name"))
        self._sel(self.pc_shot, d.get("mode", "region"))
        self.pc_macro.setPlainText(d.get("macro", ""))

    def get(self) -> dict | None:
        t = self.pc_type.currentData()
        if t == "launch":
            cmd = self.pc_cmd.text().strip()
            return {"type": t, "command": cmd, "name": self.pc_cmd_name} if cmd else None
        if t == "kwin":
            return {"type": t, "name": self.pc_kwin.currentData()}
        if t == "screenshot":
            return {"type": t, "mode": self.pc_shot.currentData()}
        if t == "lock":
            return {"type": t}
        if t == "macro":
            m = self.pc_macro.toPlainText()
            return {"type": t, "macro": m} if m.strip() else None
        return None


class ActionEditor(QWidget):
    TYPES = [("Maustaste", "mouse"), ("Tastatur-Taste / Kombination", "key"),
             ("PC-Aktion / Makro (Programm, Screenshot, Text …)", "pc"), ("Medientaste", "media"),
             ("DPI-Funktion", "dpi"), ("Scrollmodus umschalten", "scroll"), ("Profil wechseln", "profile"),
             ("Deaktiviert", "disabled"), ("Andere Funktion (unverändert lassen)", "raw")]
    PAGE_ORDER = ["mouse", "key", "media", "dpi", "scroll", "profile", "disabled", "raw", "pc"]

    def __init__(self, dpi_max: int):
        super().__init__()
        self._raw: Action | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.type_combo = QComboBox()
        for label, key in self.TYPES:
            self.type_combo.addItem(label, key)
        lay.addWidget(QLabel("Funktion:"))
        lay.addWidget(self.type_combo)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        lay.addStretch()

        # Maustaste
        w = QWidget(); f = QFormLayout(w)
        self.mouse_combo = QComboBox()
        for code, name in MOUSE_BUTTONS.items():
            self.mouse_combo.addItem(name, code)
        self.turbo = QCheckBox("Wiederholen, solange gedrückt (Turbo)")
        self.turbo_rate = QSpinBox(); self.turbo_rate.setRange(1, 255); self.turbo_rate.setValue(20)
        self.turbo_rate.setToolTip("Wiederholrate – kleiner = schneller (Werkseinstellung für Rad-Kippen: 20)")
        f.addRow("Taste:", self.mouse_combo)
        f.addRow(self.turbo)
        f.addRow("Wiederholrate:", self.turbo_rate)
        self.turbo.toggled.connect(self.turbo_rate.setEnabled)
        self.turbo_rate.setEnabled(False)
        self.stack.addWidget(w)

        # Tastatur
        w = QWidget(); v = QVBoxLayout(w)
        mods = QHBoxLayout()
        self.mod_boxes = {}
        for name in ("Strg", "Shift", "Alt", "Super", "AltGr"):
            cb = QCheckBox(name); self.mod_boxes[name] = cb; mods.addWidget(cb)
        mods.addStretch()
        v.addLayout(mods)
        row = QHBoxLayout()
        self.key_combo = QComboBox()
        self.key_combo.addItem("(keine – nur Modifier)", 0)
        for usage, label in keymap.selectable_keys():
            if usage not in keymap.MODIFIER_USAGE_TO_BIT:
                self.key_combo.addItem(label, usage)
        self.key_combo.setEditable(True)
        self.key_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.key_combo.lineEdit().setPlaceholderText(tr("Taste wählen oder tippen …"))
        row.addWidget(self.key_combo, 1)
        rec = QPushButton("⏺ Aufnehmen …")
        rec.clicked.connect(self._capture)
        row.addWidget(rec)
        v.addLayout(row)
        self._extra_mods = 0
        self.stack.addWidget(w)

        # Medien
        w = QWidget(); f = QFormLayout(w)
        self.media_combo = QComboBox()
        for code, name in MEDIA_KEYS.items():
            self.media_combo.addItem(name, code)
        f.addRow("Funktion:", self.media_combo)
        self.stack.addWidget(w)

        # DPI
        w = QWidget(); f = QFormLayout(w)
        self.dpi_combo = QComboBox()
        for code, name in DPI_OPS.items():
            self.dpi_combo.addItem(name, code)
        self.sniper_dpi = QSpinBox(); self.sniper_dpi.setRange(100, dpi_max); self.sniper_dpi.setSingleStep(50)
        self.sniper_dpi.setSuffix(" DPI"); self.sniper_dpi.setValue(400)
        f.addRow("Funktion:", self.dpi_combo)
        f.addRow("Sniper-DPI:", self.sniper_dpi)
        self.dpi_combo.currentIndexChanged.connect(
            lambda: self.sniper_dpi.setEnabled(self.dpi_combo.currentData() == 0x05))
        self.stack.addWidget(w)

        for text in ("Schaltet das Mausrad zwischen rastend und Freilauf um.",
                     "Wechselt zum nächsten Onboard-Profil.",
                     "Die Taste macht nichts mehr.",
                     ""):
            lbl = QLabel(text); lbl.setWordWrap(True)
            self.stack.addWidget(lbl)
        self.raw_label = self.stack.widget(self.stack.count() - 1)

        # PC-Aktion / Makro – kurz drücken, optional lang halten
        w = QWidget(); pv = QVBoxLayout(w); pv.setContentsMargins(0, 0, 0, 0)
        pv.addWidget(QLabel("<b>Kurz drücken:</b>"))
        self.pc_tap = PcActionWidget()
        pv.addWidget(self.pc_tap)
        self.hold_cb = QCheckBox("Lang halten (über 0,4 s) löst eine zweite Aktion aus:")
        pv.addWidget(self.hold_cb)
        self.pc_hold = PcActionWidget()
        self.pc_hold.setVisible(False)
        self.hold_cb.toggled.connect(self.pc_hold.setVisible)
        pv.addWidget(self.pc_hold)
        pv.addStretch()
        self.stack.addWidget(w)

        self.pages = {key: self.stack.widget(i) for i, key in enumerate(self.PAGE_ORDER)}
        self.type_combo.currentIndexChanged.connect(
            lambda _i: self.stack.setCurrentWidget(self.pages[self.type_combo.currentData()]))

    # --- PC-Aktion ---------------------------------------------------------------
    def current_type(self) -> str:
        return self.type_combo.currentData()

    def set_pc(self, d: dict):
        self._set_type("pc")
        self.pc_tap.set(d)
        hold = d.get("hold")
        self.hold_cb.setChecked(bool(hold))
        self.pc_hold.set(hold)

    def pc_action(self) -> dict | None:
        d = self.pc_tap.get()
        if d and self.hold_cb.isChecked():
            hold = self.pc_hold.get()
            if hold:
                d["hold"] = hold
        return d

    def _capture(self):
        dlg = KeyCaptureDialog(self)
        if dlg.exec() and dlg.result_combo:
            mods, usage = dlg.result_combo
            self._set_key(mods, usage)

    def _set_key(self, mods: int, usage: int):
        if usage in keymap.MODIFIER_USAGE_TO_BIT:
            mods |= keymap.MODIFIER_USAGE_TO_BIT[usage]
            usage = 0
        self.mod_boxes["Strg"].setChecked(bool(mods & 0x11))
        self.mod_boxes["Shift"].setChecked(bool(mods & 0x22))
        self.mod_boxes["Alt"].setChecked(bool(mods & 0x04))
        self.mod_boxes["Super"].setChecked(bool(mods & 0x88))
        self.mod_boxes["AltGr"].setChecked(bool(mods & 0x40))
        idx = self.key_combo.findData(usage)
        if idx < 0:
            self.key_combo.addItem(keymap.key_label(usage), usage)
            idx = self.key_combo.count() - 1
        self.key_combo.setCurrentIndex(idx)

    def _select(self, combo: QComboBox, data):
        i = combo.findData(data)
        if i >= 0:
            combo.setCurrentIndex(i)

    def _set_type(self, key: str):
        self.type_combo.setCurrentIndex([k for _, k in self.TYPES].index(key))

    def set_action(self, a: Action, pc: dict | None = None):
        self._raw = None
        p = a.params
        if pc:
            self.set_pc(pc)
            return
        if a.type in (ACT_MOUSE, ACT_TURBO_MOUSE) and p and p[0] in MOUSE_BUTTONS:
            self._set_type("mouse")
            self._select(self.mouse_combo, p[0])
            self.turbo.setChecked(a.type == ACT_TURBO_MOUSE)
            if a.type == ACT_TURBO_MOUSE and len(p) >= 3:
                self.turbo_rate.setValue(max(1, int.from_bytes(p[1:3], "big")))
        elif a.type == ACT_KEY and len(p) >= 2:
            self._set_type("key")
            self._set_key(p[0], p[1])
        elif a.type == ACT_MEDIA and len(p) >= 2 and int.from_bytes(p[:2], "big") in MEDIA_KEYS:
            self._set_type("media")
            self._select(self.media_combo, int.from_bytes(p[:2], "big"))
        elif a.type == ACT_DPI and p and p[0] in DPI_OPS:
            self._set_type("dpi")
            self._select(self.dpi_combo, p[0])
            if p[0] == 0x05 and len(p) >= 3:
                self.sniper_dpi.setValue(int.from_bytes(p[1:3], "big"))
            self.sniper_dpi.setEnabled(p[0] == 0x05)
        elif a.type == ACT_SCROLLMODE:
            self._set_type("scroll")
        elif a.type == ACT_PROFILE:
            self._set_type("profile")
        elif a.type == ACT_DISABLED:
            self._set_type("disabled")
        else:
            self._raw = a
            self.raw_label.setText(f"Diese Taste hat eine Funktion, die dieses Programm (noch) nicht kennt:\n"
                                   f"{a.encode().hex()}\nSie bleibt unverändert.")
            self._set_type("raw")

    def action(self) -> Action | None:
        t = self.type_combo.currentData()
        if t == "mouse":
            btn = self.mouse_combo.currentData()
            return Action.turbo_mouse(btn, self.turbo_rate.value()) if self.turbo.isChecked() else Action.mouse(btn)
        if t == "key":
            mods = 0
            for name, bit in (("Strg", 0x01), ("Shift", 0x02), ("Alt", 0x04), ("Super", 0x08), ("AltGr", 0x40)):
                if self.mod_boxes[name].isChecked():
                    mods |= bit
            # Auswahl aus getipptem Text übernehmen
            txt = self.key_combo.currentText()
            idx = self.key_combo.findText(txt, Qt.MatchFlag.MatchFixedString)
            usage = self.key_combo.itemData(idx) if idx >= 0 else self.key_combo.currentData()
            if not usage and not mods:
                return None
            if not usage:
                # Nur Modifier: zusätzlich die passende Modifier-Usage senden
                usage = next(u for u, b in keymap.MODIFIER_USAGE_TO_BIT.items() if mods & b)
            return Action.key(mods, usage)
        if t == "media":
            return Action.media(self.media_combo.currentData())
        if t == "dpi":
            return Action.dpi(self.dpi_combo.currentData(), self.sniper_dpi.value())
        if t == "scroll":
            return Action.scroll_mode_toggle()
        if t == "profile":
            return Action.profile_cycle()
        if t == "disabled":
            return Action.disabled()
        return self._raw


# ---------------------------------------------------------------------------
# Hauptfenster
# ---------------------------------------------------------------------------

class ColorButton(QPushButton):
    colorChanged = pyqtSignal()

    def __init__(self, color=(0, 255, 0)):
        super().__init__()
        self.setFixedWidth(90)
        self.set_color(color)
        self.clicked.connect(self._pick)

    def set_color(self, c):
        self.color = tuple(c)
        self.setStyleSheet(f"background-color: rgb{self.color}; border: 1px solid #666; min-height: 22px;")

    def _pick(self):
        c = QColorDialog.getColor(QColor(*self.color), self, "Farbe wählen")
        if c.isValid():
            self.set_color((c.red(), c.green(), c.blue()))
            self.colorChanged.emit()


class MainWindow(QMainWindow):
    profileApplied = pyqtSignal(int, str, str)   # Profil, Programm, Fehler
    slotEvent = pyqtSignal(str, bool)             # PC-Aktions-Taste gedrückt (True) / losgelassen (False)
    actionDone = pyqtSignal(str)                  # Fehlermeldung einer PC-Aktion ("" = ok)
    chatterDetected = pyqtSignal(str, float)      # Taste, Abstand in ms
    pollResult = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        from . import __version__
        self.setWindowTitle(f"Razer Manager {__version__}")
        self.resize(820, 620)
        self.mouse: RazerMouse | None = None
        self.events: EventThread | None = None
        self.found = None
        self.active = 1
        self.enabled: list[int] = [1]
        self.button_actions: dict[int, Action] = {}
        self._loading = False
        self._quitting = False
        self._tray_hint_shown = False
        settings.secure_existing()
        self.cfg = settings.load()
        self.light = LightController(self.cfg)
        self.stats = Stats()
        self.reader: MouseReader | None = None
        self.appwatch = AppWatcher()
        self.live_profile: int | None = None   # per Automatik live geladenes Profil
        self.current_app = ("", "")
        self.last_foreign_app = ("", "")
        self.profileApplied.connect(self._profile_applied)
        self.keywatch = None
        self.notifywatch = None
        self.slotEvent.connect(self._on_slot_event)
        self._hold_timers: dict = {}
        self._hold_fired: set = set()
        self.actionDone.connect(self._action_done)
        self.chatterDetected.connect(self._on_chatter)
        self._chatter_warned: set = set()
        self.setWindowIcon(QIcon.fromTheme("input-mouse"))
        self.setStatusBar(QStatusBar())

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # Kopfzeile
        head = QHBoxLayout()
        self.title = QLabel("Keine Razer-Maus gefunden")
        f = QFont(); f.setPointSize(14); f.setBold(True)
        self.title.setFont(f)
        head.addWidget(self.title)
        head.addStretch()
        self.live_dpi = QLabel("– DPI")
        f2 = QFont(); f2.setPointSize(18); f2.setBold(True)
        self.live_dpi.setFont(f2)
        self.live_dpi.setToolTip("Aktuelle Empfindlichkeit (live)")
        head.addWidget(self.live_dpi)
        root.addLayout(head)

        sub = QHBoxLayout()
        self.info = QLabel("")
        self.info.setStyleSheet("color: gray")
        sub.addWidget(self.info)
        sub.addStretch()
        sub.addWidget(QLabel("Profil bearbeiten:"))
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        sub.addWidget(self.profile_combo)
        mgr = QPushButton("Profile verwalten …")
        mgr.setToolTip("Festlegen, welche Profile die Profiltaste an der Unterseite durchschaltet")
        mgr.clicked.connect(self._manage_profiles)
        sub.addWidget(mgr)
        reload_btn = QPushButton("⟳ Neu laden")
        reload_btn.clicked.connect(self.connect_device)
        sub.addWidget(reload_btn)
        root.addLayout(sub)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_dpi_tab()
        self._build_buttons_tab()
        self._build_scroll_tab()
        self._build_light_tab()
        self._build_auto_tab()
        self._build_stats_tab()
        self._build_wiggler_tab()
        self._build_backup_tab()
        self._build_settings_tab()
        self._build_tray()
        self.tabs.currentChanged.connect(lambda _i: self._refresh_stats_view())

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(2000)
        self.stats_timer = QTimer(self)
        self.stats_timer.timeout.connect(self._save_stats)
        self.stats_timer.start(60000)
        self.wiggle_timer = QTimer(self)
        self.wiggle_timer.timeout.connect(self._wiggle_tick)
        self.wiggle_timer.start(1000)
        self.auto_timer = QTimer(self)
        self.auto_timer.setSingleShot(True)
        self.auto_timer.timeout.connect(self._apply_auto)

        # Bildschirmsperre -> Licht aus
        QDBusConnection.sessionBus().connect("org.freedesktop.ScreenSaver", "/ScreenSaver",
                                             "org.freedesktop.ScreenSaver", "ActiveChanged", self._on_lock)
        # Aktives Fenster (für automatische Profile)
        self._start_notifywatch()
        self.appwatch.windowActivated.connect(self._on_window)
        if not self.appwatch.start():
            self.auto_status.setText(f"Fenster-Erkennung nicht verfügbar: {self.appwatch.error}")

        self.connect_device()
        self._update_ambi_ui()
        if self.cfg["wiggler"]["enabled"]:
            self._wiggle_since = time.monotonic()
        self._update_wiggle_indicator()

    # --- Tray-Symbol ------------------------------------------------------------
    def _build_tray(self):
        self.tray = QSystemTrayIcon(QIcon.fromTheme("input-mouse"), self)
        self.tray.setToolTip("Razer Manager")
        menu = QMenu()
        menu.addAction("Razer Manager öffnen", self.show_window)
        menu.addSeparator()
        self.tray_dpi_menu = menu.addMenu("DPI-Stufe")
        self.tray_light_menu = menu.addMenu("Beleuchtung")
        self.tray_light_group = QActionGroup(self)
        for name in HW_EFFECTS + SOFT_EFFECTS:
            act = QAction(name + ("" if name in HW_EFFECTS else "  (Software)"), self, checkable=True)
            act.setData(name)
            act.triggered.connect(lambda _=False, n=name: self._tray_light(n))
            self.tray_light_group.addAction(act)
            self.tray_light_menu.addAction(act)
            if name == HW_EFFECTS[-1]:
                self.tray_light_menu.addSeparator()
        self.tray_ambi = QAction("Ambilight (Bildschirmfarben)", self, checkable=True)
        self.tray_ambi.toggled.connect(self._set_ambilight)
        if ambilight.available():
            menu.addAction(self.tray_ambi)
        menu.addSeparator()
        wmenu = menu.addMenu("Maus-Wiggler")
        self.tray_wiggle = QAction("Maus-Wiggler (wach halten)", self, checkable=True)
        self.tray_wiggle.setChecked(self.cfg["wiggler"]["enabled"])
        self.tray_wiggle.toggled.connect(self._set_wiggler)
        wmenu.addAction(self.tray_wiggle)
        wmenu.addSeparator()
        self.tray_wg_modes = QActionGroup(self)
        for key, label in wiggler.MODES.items():
            act = QAction(label, self, checkable=True); act.setData(key)
            act.triggered.connect(lambda _=False, k=key: (self._wg_set("mode", k),
                                                         self.wiggle_mode.setCurrentIndex(self.wiggle_mode.findData(k))))
            self.tray_wg_modes.addAction(act); wmenu.addAction(act)
        wmenu.addSeparator()
        self.tray_wg_rec = wmenu.addAction("⏺ Bewegung aufnehmen …", self._wiggle_record_toggle)
        wmenu.addAction("▶ Jetzt einmal abspielen", lambda: self._wiggle_play(manual=True))
        ivm = wmenu.addMenu("Abspielen alle …")
        self.tray_wg_iv = QActionGroup(self)
        for label, sec in (("15 Sekunden", 15), ("30 Sekunden", 30), ("1 Minute", 60), ("2 Minuten", 120),
                           ("5 Minuten", 300), ("10 Minuten", 600)):
            act = QAction(label, self, checkable=True); act.setData(sec)
            act.triggered.connect(lambda _=False, v=sec: self.wiggle_iv.setValue(v))
            self.tray_wg_iv.addAction(act); ivm.addAction(act)
        offm = wmenu.addMenu("Automatisch aus nach …")
        self.tray_wg_off = QActionGroup(self)
        for label, mins in (("30 Minuten", 30), ("1 Stunde", 60), ("2 Stunden", 120), ("4 Stunden", 240),
                            ("8 Stunden", 480), ("nie", 0)):
            act = QAction(label, self, checkable=True); act.setData(mins)
            act.triggered.connect(lambda _=False, v=mins: self.wiggle_off.setValue(v))
            self.tray_wg_off.addAction(act); offm.addAction(act)
        wmenu.addAction("Einstellungen …", lambda: (self.show_window(), self.tabs.setCurrentWidget(
            self.wiggle_cb.parentWidget())))
        menu.addSeparator()
        menu.addAction("Beenden", self.quit_app)
        menu.aboutToShow.connect(self._refresh_tray_menu)
        menu.aboutToShow.connect(self._sync_wiggler_ui)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.show_window() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self._tray_menu = menu
        self.tray.show()

    def _refresh_tray_menu(self):
        self.tray_dpi_menu.clear()
        if self.mouse:
            try:
                st = self.mouse.get_stages(0)
                for i, (x, y) in enumerate(st.stages, 1):
                    act = self.tray_dpi_menu.addAction(f"Stufe {i}: {x} DPI")
                    act.setCheckable(True)
                    act.setChecked(i == st.active)
                    act.triggered.connect(lambda _=False, i=i, st=st: self._tray_stage(st, i))
            except (RazerError, OSError):
                pass
        self._update_ambi_ui()
        current = (self.cfg["software_light"]["effect"] if self.cfg["light_mode"] == "software"
                   else self.cfg["hardware_light"]["effect"])
        for act in self.tray_light_group.actions():
            act.setChecked(act.data() == current)

    def _tray_stage(self, st: DpiStages, i: int):
        st.active = i
        for p in (self._live(), 0):
            self._guard(self.mouse.set_stages, p, st)
        self._guard(self.mouse.set_dpi, *st.stages[i - 1])
        self._on_event("dpi", st.stages[i - 1])
        if self.edit_profile == self._live():
            self._show_stages(st)

    def _tray_light(self, name: str):
        self.effect_combo.setCurrentIndex(self.effect_combo.findData(name))
        self._apply_light()

    def show_window(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def notify(self, text: str, icon: str = "input-mouse"):
        text = tr(text)
        if not osd.show(text, icon) and self.tray.isVisible():
            self.tray.showMessage("Razer Manager", text, QIcon.fromTheme(icon), 1500)

    def quit_app(self):
        self._quitting = True
        self.close()

    # --- Verbindung -----------------------------------------------------------
    def connect_device(self):
        self.light.set_mouse(None)
        self._stop_reader()
        self._stop_keywatch()
        if self.events:
            self.events.stop()
            self.events = None
        if self.mouse:
            self.mouse.close()
            self.mouse = None
        devs = find_devices()
        self.tabs.setEnabled(False)
        if not devs:
            self.title.setText("Keine Razer-Maus gefunden")
            self.info.setText("Maus einstecken – das Programm verbindet sich automatisch.")
            return
        try:
            self.found = devs[0]
            self.mouse = RazerMouse(devs[0])
            m = self.mouse
            self.enabled = m.enabled_profiles()
            guess = m.active_profile()
            self.active = m.detect_live_profile(self.enabled) or (guess if guess in self.enabled else self.enabled[0])
            self.title.setText(m.model.name + ("" if devs[0].model else "  (unbekanntes Modell – Lernmodus nutzen)"))
            self.info.setText(f"Firmware {m.firmware()}  ·  Seriennr. {m.serial()}  ·  {devs[0].control}")
            self._loading = True
            self.profile_combo.clear()
            for p in range(1, m.model.profiles + 1):
                self.profile_combo.addItem(self._profile_label(p), p)
            self.profile_combo.setCurrentIndex(self.active - 1)
            self._loading = False
            x, _ = m.get_dpi()
            self.live_dpi.setText(f"{x} DPI")
            self.poll_combo.blockSignals(True)
            self.poll_combo.setCurrentText(f"{m.get_polling_rate()} Hz")
            self.poll_combo.blockSignals(False)
            self._auto_backup()
            self.load_profile()
            self._load_light()
            self.tabs.setEnabled(True)
            if devs[0].events:
                self.events = EventThread(devs[0].events)
                self.events.event.connect(self._on_event)
                self.events.start()
            stage, sniper, _ = self._live_stage()
            self.light.set_initial_stage(stage)
            self.light.set_mouse(m)
            self._start_reader()
            self._start_keywatch()
            self.live_profile = None
            if self.cfg["auto_profiles"]["enabled"]:
                self._apply_auto()
            self._set_tray_tip(f"Razer Manager – {m.model.name}\n{x} DPI · Profil {self.active}")
            self.statusBar().showMessage("Verbunden – ohne Kernelmodul, Secure Boot bleibt an.", 5000)
        except (RazerError, OSError) as e:
            self.mouse = None
            self.title.setText("Verbindungsfehler")
            self.info.setText(str(e))

    def _tick(self):
        if not self.mouse:
            if find_devices():
                self.connect_device()
            return
        try:
            self.mouse.get_dpi()          # Lebenszeichen; Profilwechsel kommen als Meldung der Maus
        except OSError:
            self.statusBar().showMessage("Maus getrennt.", 5000)
            self.connect_device()
            return
        except RazerError:
            pass
        a = self.active
        self._update_ambi_ui()
        amb = self.light.ambi
        if amb is not None:
            if amb.new_token and amb.new_token != self.cfg.get("ambilight_token"):
                self.cfg["ambilight_token"] = amb.new_token
                settings.save(self.cfg)
            if amb.state.startswith("Fehler") and not getattr(self, "_ambi_err_shown", False):
                self._ambi_err_shown = True
                self.statusBar().showMessage(f"Ambilight: {amb.state}", 8000)
        if self.light.engine_failed():
            # Effekt wurde unterbrochen (z. B. Standby) -> neu starten
            self.light.refresh()
        self._refresh_stats_view()

    def _profile_label(self, p: int) -> str:
        if p == self.active:
            return f"Profil {p}  (aktiv)"
        if p not in getattr(self, "enabled", [p]):
            return f"Profil {p}  (nicht in der Profiltaste)"
        return f"Profil {p}"

    def _refresh_profile_labels(self):
        for i in range(self.profile_combo.count()):
            self.profile_combo.setItemText(i, self._profile_label(self.profile_combo.itemData(i)))

    def _set_active_profile(self, a: int, announce: bool = True):
        following = self.edit_profile == self.active
        self.active = a
        self._loading = True
        self._refresh_profile_labels()
        if following:
            self.profile_combo.setCurrentIndex(a - 1)
        self._loading = False
        if following:
            self.load_profile()
        self.statusBar().showMessage(f"Profil {a} an der Maus aktiviert.", 4000)
        if announce and self.cfg["osd"]:
            self.notify(f"Profil {a}")
        # Die Maus hat das neue Profil live geladen; eine Automatik-Regel hat aber Vorrang
        self.live_profile = None
        stage, _sn, _st = self._live_stage()
        self.light.on_stage(stage, False)
        if self.cfg["auto_profiles"]["enabled"]:
            self._apply_auto()
        self._update_auto_status()

    def _on_profile_switch(self):
        """Profiltaste gedrückt: nächstes aktiviertes Profil (bzw. per Inhaltsvergleich erkanntes)."""
        en = self.enabled or [1]
        nxt = en[(en.index(self.active) + 1) % len(en)] if self.active in en else en[0]
        det = None
        try:
            det = self.mouse.detect_live_profile(en)
        except (RazerError, OSError):
            pass
        self._set_active_profile(det or nxt)

    def _manage_profiles(self):
        if not self.mouse:
            return
        dlg = QDialog(self); dlg.setWindowTitle("Profile verwalten")
        lay = QVBoxLayout(dlg)
        info = QLabel("Die Profiltaste an der Unterseite schaltet der Reihe nach durch die hier angehakten Profile. "
                      "Inhalte (DPI, Tasten, Scrollrad) bleiben beim An- und Abhaken erhalten.")
        info.setWordWrap(True); lay.addWidget(info)
        boxes = {}
        for p in range(1, self.mouse.model.profiles + 1):
            cb = QCheckBox(f"Profil {p}" + ("  (immer aktiv)" if p == 1 else ""))
            cb.setChecked(p in self.enabled); cb.setEnabled(p != 1)
            lay.addWidget(cb); boxes[p] = cb
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject); lay.addWidget(bb)
        if not dlg.exec():
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for p, cb in boxes.items():
                if cb.isChecked() and p not in self.enabled:
                    self.mouse.enable_profile(p)
                elif not cb.isChecked() and p in self.enabled:
                    self.mouse.disable_profile(p)
            self.enabled = self.mouse.enabled_profiles()
            # Aktivieren/Deaktivieren schaltet die Maus um -> neu ermitteln
            guess = self.mouse.active_profile()
            self.active = self.mouse.detect_live_profile(self.enabled) or (
                guess if guess in self.enabled else self.enabled[0])
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self._set_active_profile(self.active, announce=False)
        self.statusBar().showMessage("Profiltaste schaltet jetzt durch: " +
                                     ", ".join(f"Profil {p}" for p in self.enabled), 6000)

    def _live_stage(self, dpi: int | None = None):
        """(Stufe, Sniper?, Stufen) des Live-Profils. Sniper = DPI passt nicht zur aktiven Stufe."""
        try:
            st = self.mouse.get_stages(0)
            if dpi is None:
                dpi = self.mouse.get_dpi()[0]
        except (RazerError, OSError, AttributeError):
            return None, False, None
        if st.stages and 1 <= st.active <= len(st.stages) and st.stages[st.active - 1][0] == dpi:
            return st.active, False, st
        return None, True, st

    def _on_event(self, kind, value):
        if kind == "profile_switch":
            QTimer.singleShot(150, self._on_profile_switch)   # Maus kurz fertig kopieren lassen
            return
        if kind == "dpi":
            self.live_dpi.setText(f"{value[0]} DPI")
            stage, sniper, st = self._live_stage(value[0])
            if stage and self.edit_profile == self._live():
                for i, (rb, sx, sy) in enumerate(self.stage_rows):
                    if i == stage - 1:
                        rb.setChecked(True)
            self.light.on_stage(stage, sniper)
            if self.reader:
                self.reader.dpi = value[0]
            if stage and self.cfg["stats"]:
                with self.stats.lock:
                    self.stats.day()["dpi_changes"] += 1
            if self.mouse:
                self._set_tray_tip(f"Razer Manager – {self.mouse.model.name}\n"
                                     f"{value[0]} DPI · Profil {self._live()}")
            if self.cfg["osd"]:
                self.notify(f"Sniper: {value[0]} DPI" if sniper else
                            f"{value[0]} DPI" + (f"  (Stufe {stage})" if stage else ""))
        elif kind == "free_spin":
            self.cb_freespin.blockSignals(True)
            self.cb_freespin.setChecked(value)
            self.cb_freespin.blockSignals(False)
            if self.cfg["osd"]:
                self.notify("Mausrad: Freilauf" if value else "Mausrad: rastend")

    @property
    def edit_profile(self) -> int:
        return self.profile_combo.currentData() or 1

    def _live(self) -> int:
        """Profil, das gerade live in der Maus läuft (Automatik oder an der Maus gewählt)."""
        return self.live_profile or self.active

    def _targets(self) -> list[int]:
        """Profile, in die geschrieben wird: gewähltes Profil (+ Live-Profil 0, wenn es gerade läuft)."""
        p = self.edit_profile
        return [p, 0] if p == self._live() else [p]

    def _profile_changed(self):
        if not self._loading and self.mouse:
            self.load_profile()

    def _guard(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", f"Die Maus hat den Befehl nicht angenommen:\n{e}")

    def load_profile(self):
        m, p = self.mouse, self.edit_profile
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            st = m.get_stages(p)
            self._show_stages(st)
            self.button_actions = {b.id: m.get_button(p, b.id) for b in m.model.buttons}
            self._refresh_button_list()
            if m.model.scroll_features:
                s = m.get_scroll(p)
                for cb, key in ((self.cb_freespin, "free_spin"), (self.cb_accel, "acceleration"),
                                (self.cb_smartreel, "smart_reel")):
                    cb.blockSignals(True); cb.setChecked(s[key]); cb.blockSignals(False)
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", f"Profil konnte nicht gelesen werden:\n{e}")
        finally:
            QApplication.restoreOverrideCursor()

    # --- Tab: DPI ---------------------------------------------------------------
    def _build_dpi_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        box = QGroupBox("DPI-Stufen (werden mit der DPI-Taste durchgeschaltet)")
        g = QGridLayout(box)
        top = QHBoxLayout()
        top.addWidget(QLabel("Anzahl Stufen:"))
        self.stage_count = QSpinBox(); self.stage_count.setRange(1, 5)
        self.stage_count.valueChanged.connect(self._update_stage_rows)
        top.addWidget(self.stage_count)
        self.xy_split = QCheckBox("X- und Y-Achse getrennt einstellen")
        self.xy_split.toggled.connect(self._update_stage_rows)
        top.addSpacing(20); top.addWidget(self.xy_split); top.addStretch()
        g.addLayout(top, 0, 0, 1, 4)
        g.addWidget(QLabel("<b>Aktiv</b>"), 1, 0)
        g.addWidget(QLabel("<b>DPI (X)</b>"), 1, 1)
        self.y_header = QLabel("<b>DPI (Y)</b>"); g.addWidget(self.y_header, 1, 2)
        self.stage_group = QButtonGroup(self)
        self.stage_rows = []
        dpi_max = 26000
        for i in range(5):
            rb = QRadioButton(f"Stufe {i + 1}")
            sx = QSpinBox(); sx.setRange(100, dpi_max); sx.setSingleStep(50); sx.setSuffix(" DPI")
            sy = QSpinBox(); sy.setRange(100, dpi_max); sy.setSingleStep(50); sy.setSuffix(" DPI")
            self.stage_group.addButton(rb, i)
            g.addWidget(rb, i + 2, 0); g.addWidget(sx, i + 2, 1); g.addWidget(sy, i + 2, 2)
            self.stage_rows.append((rb, sx, sy))
        g.setColumnStretch(3, 1)
        v.addWidget(box)
        btns = QHBoxLayout()
        apply = QPushButton("✔ DPI-Stufen übernehmen")
        apply.clicked.connect(self._apply_stages)
        btns.addWidget(apply)
        btns.addStretch()
        v.addLayout(btns)

        pbox = QGroupBox("Abfragerate (Polling Rate)")
        pl = QHBoxLayout(pbox)
        self.poll_combo = QComboBox()
        for hz in (1000, 500, 125):
            self.poll_combo.addItem(f"{hz} Hz", hz)
        self.poll_combo.currentIndexChanged.connect(
            lambda: self.mouse and self._guard(self.mouse.set_polling_rate, self.poll_combo.currentData()))
        pl.addWidget(self.poll_combo); pl.addWidget(QLabel("wird sofort übernommen")); pl.addStretch()
        v.addWidget(pbox)
        hint = QLabel("Tipp: Die DPI der Sniper-Taste stellst du im Reiter „Tasten“ bei der Sniper-Taste ein.")
        hint.setStyleSheet("color: gray"); hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch()
        self.tabs.addTab(w, "Empfindlichkeit (DPI)")

    def _show_stages(self, st: DpiStages):
        split = any(x != y for x, y in st.stages)
        self.xy_split.blockSignals(True); self.xy_split.setChecked(split); self.xy_split.blockSignals(False)
        defaults = [400, 800, 1600, 3200, 6400]
        for i, (rb, sx, sy) in enumerate(self.stage_rows):
            x, y = st.stages[i] if i < len(st.stages) else (defaults[i], defaults[i])
            sx.setValue(x); sy.setValue(y)
        self.stage_count.setValue(max(1, len(st.stages)))
        idx = max(0, min(st.active, len(st.stages)) - 1)
        self.stage_rows[idx][0].setChecked(True)
        self._update_stage_rows()

    def _update_stage_rows(self):
        n, split = self.stage_count.value(), self.xy_split.isChecked()
        self.y_header.setVisible(split)
        for i, (rb, sx, sy) in enumerate(self.stage_rows):
            on = i < n
            rb.setVisible(on); sx.setVisible(on); sy.setVisible(on and split)
        if self.stage_group.checkedId() >= n:
            self.stage_rows[n - 1][0].setChecked(True)

    def _apply_stages(self):
        n = self.stage_count.value()
        split = self.xy_split.isChecked()
        stages = [(sx.value(), sy.value() if split else sx.value()) for _, sx, sy in self.stage_rows[:n]]
        active = max(0, self.stage_group.checkedId()) + 1
        st = DpiStages(active, stages)
        try:
            for p in self._targets():
                self.mouse.set_stages(p, st)
            if self.edit_profile == self._live():
                self.mouse.set_dpi(*stages[active - 1])
                self.light.on_stage(active, False)
                self.live_dpi.setText(f"{stages[active - 1][0]} DPI")
            self.statusBar().showMessage(f"DPI-Stufen in Profil {self.edit_profile} gespeichert.", 4000)
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))

    # --- Tab: Tasten --------------------------------------------------------------
    def _build_buttons_tab(self):
        w = QWidget(); h = QHBoxLayout(w)
        left = QVBoxLayout()
        self.btn_list = QListWidget()
        self.btn_list.setMinimumWidth(360)
        self.btn_list.currentRowChanged.connect(self._button_selected)
        left.addWidget(self.btn_list)
        reset_all = QPushButton("Alle Tasten auf Werkseinstellung")
        reset_all.clicked.connect(self._reset_all_buttons)
        left.addWidget(reset_all)
        h.addLayout(left, 1)

        right = QGroupBox("Belegung")
        rv = QVBoxLayout(right)
        self.editor = ActionEditor(26000)
        rv.addWidget(self.editor, 1)
        row = QHBoxLayout()
        apply = QPushButton("✔ Übernehmen")
        apply.clicked.connect(self._apply_button)
        factory = QPushButton("Werkseinstellung")
        factory.clicked.connect(self._reset_button)
        row.addWidget(apply); row.addWidget(factory)
        rv.addLayout(row)
        note = QLabel("Die Belegung wird direkt in der Maus gespeichert und funktioniert danach "
                      "auch ohne dieses Programm (auch unter Windows / an anderen PCs).")
        note.setWordWrap(True); note.setStyleSheet("color: gray")
        rv.addWidget(note)
        h.addWidget(right, 1)
        self.tabs.addTab(w, "Tasten")

    def _refresh_button_list(self):
        row = max(0, self.btn_list.currentRow())
        self.btn_list.blockSignals(True)
        self.btn_list.clear()
        for b in self.mouse.model.buttons:
            a = self.button_actions.get(b.id)
            txt = f"{b.name}\n    → {self._describe(a) if a else '?'}"
            it = QListWidgetItem(txt)
            if a and a.encode() != b.factory:
                f = it.font(); f.setBold(True); it.setFont(f)
            self.btn_list.addItem(it)
        self.btn_list.blockSignals(False)
        self.btn_list.setCurrentRow(row)
        self._button_selected(row)

    def _button_selected(self, row):
        if not self.mouse or row < 0 or row >= len(self.mouse.model.buttons):
            return
        b = self.mouse.model.buttons[row]
        a = self.button_actions.get(b.id, Action.decode(b.factory))
        self.editor.set_action(a, self._pc_for(a))

    def _write_button(self, bid: int, action: Action):
        for t in self._targets():
            self.mouse.set_button(t, bid, action)
        self.button_actions[bid] = self.mouse.get_button(self.edit_profile, bid)

    # --- PC-Aktionen ----------------------------------------------------------------
    def _slot_of(self, a: Action | None) -> str | None:
        if a and a.type == ACT_KEY and len(a.params) >= 2 and (a.params[0], a.params[1]) in actions.SLOTS:
            return actions.slot_key(a.params[0], a.params[1])
        return None

    def _pc_for(self, a: Action | None) -> dict | None:
        slot = self._slot_of(a)
        return self.cfg["pc_actions"].get(slot) if slot else None

    def _describe(self, a: Action) -> str:
        pc = self._pc_for(a)
        return ("⚙ " + actions.describe(pc)) if pc else describe(a)

    def _slot_for_button(self, bid: int) -> str | None:
        """Kombination für diese Taste: bisherige weiterverwenden, sonst eine freie suchen."""
        cur = self._slot_of(self.button_actions.get(bid))
        if cur:
            # nur wiederverwenden, wenn kein anderes Profil dieselbe Kombination nutzt
            users = self._slot_users().get(cur, set())
            if users <= {(self.edit_profile, bid), (0, bid)}:
                return cur
        used = set(self._slot_users())
        for m, k in actions.SLOTS:
            sk = actions.slot_key(m, k)
            if sk not in used:
                return sk
        return None

    def _slot_users(self) -> dict[str, set]:
        """Welche (Profil, Taste) nutzt welche Kombination – über alle Profile."""
        users: dict[str, set] = {}
        for p in range(0, self.mouse.model.profiles + 1):
            for b in self.mouse.model.buttons:
                try:
                    sk = self._slot_of(self.mouse.get_button(p, b.id))
                except (RazerError, OSError):
                    continue
                if sk:
                    users.setdefault(sk, set()).add((p, b.id))
        # nicht mehr benutzte Einträge aufräumen
        for sk in list(self.cfg["pc_actions"]):
            if sk not in users:
                del self.cfg["pc_actions"][sk]
        return users

    def _start_keywatch(self):
        self._stop_keywatch()
        if self.found and self.found.keys:
            self.keywatch = actions.KeyWatcher(self.found.keys, self.slotEvent.emit)
            self.keywatch.start()

    def _stop_keywatch(self):
        if self.keywatch:
            self.keywatch.stop()
            self.keywatch = None

    HOLD_MS = 400

    def _on_slot_event(self, slot: str, pressed: bool):
        """Maus-Taste mit PC-Aktion gedrückt/losgelassen. Kurz = Aktion, lang halten = zweite Aktion."""
        pc = self.cfg["pc_actions"].get(slot)
        if not pc:
            return
        hold = pc.get("hold")
        if pressed:
            if hold:
                t = QTimer(self); t.setSingleShot(True)
                t.timeout.connect(lambda s=slot, h=hold: (self._hold_fired.add(s), self._run_pc(h)))
                self._hold_timers[slot] = t
                self._hold_fired.discard(slot)
                t.start(self.HOLD_MS)
            return
        t = self._hold_timers.pop(slot, None)
        if t and t.isActive():
            t.stop()
            self._run_pc(pc)
        elif slot in self._hold_fired:
            self._hold_fired.discard(slot)
        elif not hold:
            self._run_pc(pc)

    def _on_slot(self, slot: str):
        pc = self.cfg["pc_actions"].get(slot)
        if pc:
            self._run_pc(pc)

    def _run_pc(self, pc: dict):
        if pc["type"] == "macro":
            threading.Thread(target=lambda: self.actionDone.emit(actions.run_action(pc) or ""), daemon=True).start()
        else:
            err = actions.run_action(pc)
            if err:
                self.actionDone.emit(err)

    def _action_done(self, err: str):
        if err:
            self.notify(f"PC-Aktion: {err}", "dialog-warning")

    def _apply_button(self):
        row = self.btn_list.currentRow()
        if row < 0:
            return
        b = self.mouse.model.buttons[row]
        pc = None
        if self.editor.current_type() == "pc":
            pc = self.editor.pc_action()
            if not pc:
                QMessageBox.information(self, "Hinweis", "Bitte einen Befehl, ein Programm bzw. einen Makro-Text angeben.")
                return
            for part in (pc, pc.get("hold") or {}):
                if part.get("type") == "macro":
                    try:
                        from .vkbd import parse_macro
                        parse_macro(part["macro"])
                    except ValueError as e:
                        QMessageBox.warning(self, "Makro", f"Das Makro enthält einen Fehler:\n{e}")
                        return
            slot = self._slot_for_button(b.id)
            if not slot:
                QMessageBox.warning(self, "Voll", "Alle 24 freien Tastenkombinationen sind belegt.")
                return
            mods, usage = (int(x, 16) for x in slot.split(":"))
            a = Action.key(mods, usage)
        else:
            a = self.editor.action()
        if a is None:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst eine Taste auswählen oder aufnehmen.")
            return
        # Schutz: nie ohne Linksklick dastehen
        others = [x for bid, x in self.button_actions.items() if bid != b.id]
        has_left = (a.type == ACT_MOUSE and a.params[:1] == b"\x01") or any(
            x.type == ACT_MOUSE and x.params[:1] == b"\x01" for x in others)
        if not has_left:
            QMessageBox.warning(self, "Abgebrochen",
                                "Dann hätte keine Taste mehr einen Linksklick – das wird verhindert.")
            return
        if b.id == 0x01 and not (a.type == ACT_MOUSE and a.params[:1] == b"\x01"):
            if QMessageBox.question(self, "Linke Maustaste ändern?",
                                    "Willst du wirklich die linke Maustaste umbelegen?") != QMessageBox.StandardButton.Yes:
                return
        try:
            if pc:
                self.cfg["pc_actions"][slot] = pc
                settings.save(self.cfg)
                if not self.keywatch:
                    QMessageBox.information(self, "Hinweis", "PC-Aktionen funktionieren nur, solange der "
                                            "Razer Manager läuft (Tray).")
            self._write_button(b.id, a)
            self.statusBar().showMessage(f"{b.name}: {self._describe(a)} (Profil {self.edit_profile})", 5000)
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
        self._refresh_button_list()

    def _reset_button(self):
        row = self.btn_list.currentRow()
        if row < 0:
            return
        b = self.mouse.model.buttons[row]
        self._guard(self._write_button, b.id, Action.decode(b.factory))
        self._refresh_button_list()

    def _reset_all_buttons(self):
        if QMessageBox.question(self, "Zurücksetzen", f"Alle Tasten in Profil {self.edit_profile} "
                                "auf Werkseinstellung setzen?") != QMessageBox.StandardButton.Yes:
            return
        for b in self.mouse.model.buttons:
            self._guard(self._write_button, b.id, Action.decode(b.factory))
        self._refresh_button_list()

    # --- Tab: Scrollrad -------------------------------------------------------------
    def _build_scroll_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        self.cb_freespin = QCheckBox("Freilauf (Mausrad dreht frei, ohne Rasten)")
        self.cb_accel = QCheckBox("Scroll-Beschleunigung (schnelles Drehen scrollt weiter)")
        self.cb_smartreel = QCheckBox("Smart-Reel (wechselt bei schnellem Drehen automatisch in den Freilauf)")
        for cb, key in ((self.cb_freespin, "free_spin"), (self.cb_accel, "acceleration"),
                        (self.cb_smartreel, "smart_reel")):
            cb.toggled.connect(lambda on, k=key: self.mouse and self._guard(
                lambda: [self.mouse.set_scroll(p, **{k: on}) for p in self._targets()]))
            v.addWidget(cb)
        hint = QLabel("Änderungen werden sofort übernommen. Der Freilauf lässt sich auch mit der "
                      "Scrollmodus-Taste an der Maus umschalten.")
        hint.setWordWrap(True); hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        v.addStretch()
        self.tabs.addTab(w, "Scrollrad")

    # --- Tab: Beleuchtung -----------------------------------------------------------
    def _build_light_tab(self):
        w = QWidget(); outer = QHBoxLayout(w)
        left = QVBoxLayout(); right = QVBoxLayout()
        outer.addLayout(left, 3); outer.addLayout(right, 2)

        zbox = QGroupBox("Zonen")
        zl = QHBoxLayout(zbox)
        self.zone_boxes = {}
        for zid, name in {0x01: "Mausrad", 0x04: "Logo", 0x0A: "Unterbodenleiste"}.items():
            cb = QCheckBox(name); cb.setChecked(True)
            cb.toggled.connect(self._live_update)
            self.zone_boxes[zid] = cb; zl.addWidget(cb)
        zl.addStretch()
        left.addWidget(zbox)

        ebox = QGroupBox("Effekt")
        f = QFormLayout(ebox)
        self.effect_combo = QComboBox()
        for name in HW_EFFECTS:
            self.effect_combo.addItem(name, name)
        self.effect_combo.insertSeparator(self.effect_combo.count())
        for name in SOFT_EFFECTS:
            if (name == "Musik" and not audio.available()) or (name == "Ambilight" and not ambilight.available()):
                continue
            self.effect_combo.addItem(f"{name}  (Software)", name)
        self.color1 = ColorButton((0, 255, 0))
        self.color2 = ColorButton((0, 0, 255))
        self.color1.colorChanged.connect(self._live_update)
        self.color2.colorChanged.connect(self._live_update)
        self.direction = QComboBox(); self.direction.addItem("Richtung 1", 1); self.direction.addItem("Richtung 2", 2)
        self.speed = QSlider(Qt.Orientation.Horizontal); self.speed.setRange(1, 10); self.speed.setValue(5)
        self.speed.valueChanged.connect(self._live_update)
        self.color1_label = QLabel("Farbe:")
        self.color2_label = QLabel("Zweite Farbe:")
        self.speed_label = QLabel("Tempo:")
        f.addRow("Effekt:", self.effect_combo)
        f.addRow(self.color1_label, self.color1)
        f.addRow(self.color2_label, self.color2)
        f.addRow(self.speed_label, self.speed)
        f.addRow("Welle:", self.direction)
        self.effect_combo.currentIndexChanged.connect(self._effect_changed)
        left.addWidget(ebox)
        self.light_hint = QLabel(""); self.light_hint.setWordWrap(True)
        self.light_hint.setStyleSheet("color: gray")
        left.addWidget(self.light_hint)
        apply = QPushButton("✔ Effekt übernehmen")
        apply.clicked.connect(self._apply_light)
        left.addWidget(apply, 0, Qt.AlignmentFlag.AlignLeft)

        bbox = QGroupBox("Helligkeit")
        bl = QHBoxLayout(bbox)
        self.bright = QSlider(Qt.Orientation.Horizontal); self.bright.setRange(0, 100)
        self.bright_lbl = QLabel("70 %")
        self.bright.valueChanged.connect(lambda val: self.bright_lbl.setText(f"{val} %"))
        self.bright.valueChanged.connect(self._live_update)
        self.bright.sliderReleased.connect(self._apply_brightness)
        bl.addWidget(self.bright, 1); bl.addWidget(self.bright_lbl)
        left.addWidget(bbox)
        left.addStretch()

        # DPI-Stufenfarben
        sbox = QGroupBox("DPI-Stufen in Farbe anzeigen")
        sv = QVBoxLayout(sbox)
        sc = self.cfg["stage_colors"]
        self.stage_mode = QComboBox()
        for label, key in (("Aus", "off"), ("Leiste blitzt beim Wechsel kurz auf", "flash"),
                           ("Mausrad zeigt die Stufe dauerhaft", "wheel"), ("Beides", "both")):
            self.stage_mode.addItem(label, key)
        self.stage_mode.setCurrentIndex(max(0, self.stage_mode.findData(sc.get("mode", "off"))))
        self.stage_mode.currentIndexChanged.connect(self._stage_colors_changed)
        sv.addWidget(self.stage_mode)
        grid = QGridLayout()
        self.stage_color_btns = []
        for i in range(5):
            b = ColorButton(tuple(sc["colors"][i]))
            b.setFixedWidth(60)
            b.colorChanged.connect(self._stage_colors_changed)
            grid.addWidget(QLabel(f"Stufe {i + 1}"), 0, i, Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(b, 1, i)
            self.stage_color_btns.append(b)
        sv.addLayout(grid)
        row = QHBoxLayout()
        self.sniper_cb = QCheckBox("Sniper-Taste: Maus leuchtet beim Halten in")
        self.sniper_cb.setChecked(sc.get("sniper", True))
        self.sniper_cb.toggled.connect(self._stage_colors_changed)
        self.sniper_color = ColorButton(tuple(sc.get("sniper_color", (255, 0, 0))))
        self.sniper_color.setFixedWidth(60)
        self.sniper_color.colorChanged.connect(self._stage_colors_changed)
        row.addWidget(self.sniper_cb); row.addWidget(self.sniper_color); row.addStretch()
        sv.addLayout(row)
        shint = QLabel("Wird über den gewählten Effekt gelegt. Braucht das laufende Programm (Tray).")
        shint.setWordWrap(True); shint.setStyleSheet("color: gray")
        sv.addWidget(shint)
        right.addWidget(sbox)

        nbox = QGroupBox("Benachrichtigungen")
        nl = QVBoxLayout(nbox)
        nb = self.cfg["notify_blink"]
        nrow = QHBoxLayout()
        self.nb_cb = QCheckBox("Maus blinkt bei neuer Benachrichtigung in")
        self.nb_cb.setChecked(nb["enabled"])
        self.nb_color = ColorButton(tuple(nb["color"])); self.nb_color.setFixedWidth(60)
        nrow.addWidget(self.nb_cb); nrow.addWidget(self.nb_color); nrow.addStretch()
        nl.addLayout(nrow)
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Nur für:"))
        self.nb_apps = QLineEdit(nb.get("apps", ""))
        self.nb_apps.setPlaceholderText("leer = alle Programme, sonst z. B. Thunderbird, Signal")
        frow.addWidget(self.nb_apps, 1)
        nl.addLayout(frow)
        self.nb_seen = QLabel("Zuletzt gemeldet: –"); self.nb_seen.setStyleSheet("color: gray")
        self.nb_seen.setWordWrap(True)
        nl.addWidget(self.nb_seen)
        self.nb_cb.toggled.connect(self._notify_cfg_changed)
        self.nb_color.colorChanged.connect(self._notify_cfg_changed)
        self.nb_apps.editingFinished.connect(self._notify_cfg_changed)
        right.addWidget(nbox)

        abox = QGroupBox("Ambilight (Bildschirmfarben)")
        al = QVBoxLayout(abox)
        self.ambi_status = QLabel(""); self.ambi_status.setWordWrap(True)
        al.addWidget(self.ambi_status)
        arow = QHBoxLayout()
        self.ambi_btn = QPushButton("Einschalten")
        self.ambi_btn.clicked.connect(lambda: self._set_ambilight(not self._ambilight_active()))
        self.ambi_forget = QPushButton("Freigabe vergessen")
        self.ambi_forget.setToolTip("KDE fragt beim nächsten Einschalten wieder, welcher Bildschirm geteilt werden darf.")
        self.ambi_forget.clicked.connect(self._forget_ambilight)
        arow.addWidget(self.ambi_btn); arow.addWidget(self.ambi_forget); arow.addStretch()
        al.addLayout(arow)
        if ambilight.available():
            right.addWidget(abox)

        lbox = QGroupBox("Sperre")
        ll = QVBoxLayout(lbox)
        self.lock_cb = QCheckBox("Licht aus, wenn der Bildschirm gesperrt ist")
        self.lock_cb.setChecked(self.cfg["lock_off"])
        self.lock_cb.toggled.connect(lambda on: self._set_cfg("lock_off", on))
        ll.addWidget(self.lock_cb)
        right.addWidget(lbox)
        right.addStretch()

        self.tabs.addTab(w, "Beleuchtung")
        self._save_timer = QTimer(self); self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(lambda: settings.save(self.cfg))
        self._hw_speed_timer = QTimer(self); self._hw_speed_timer.setSingleShot(True)
        self._hw_speed_timer.timeout.connect(self._apply_light)
        self._effect_changed()

    def _current_effect(self) -> str:
        return self.effect_combo.currentData() or "Spektrum"

    def _effect_changed(self, *_):
        eff = self._current_effect()
        soft = eff in SOFT_EFFECTS
        self.color1.setEnabled(eff == "Statisch" or (soft and eff not in ("Regenbogen-Welle", "Ambilight")))
        two = eff in ("Atmen (2 Farben)", "Reaktiv", "Sternenhimmel", "Lauflicht", "Musik")
        self.color2.setEnabled(two)
        labels = {"Reaktiv": ("Klick-Farbe:", "Hintergrund:"), "Lauflicht": ("Farbe:", "Hintergrund:"),
                  "Musik": ("Farbe leise:", "Farbe laut:")}
        c1, c2 = labels.get(eff, ("Farbe:", "Zweite Farbe:"))
        self.color1_label.setText(c1); self.color2_label.setText(c2)
        self.speed_label.setText("Empfindlichkeit:" if eff == "Musik" else "Tempo:")
        self.speed.setEnabled(soft or eff in ("Spektrum", "Welle"))
        self.direction.setEnabled(eff == "Welle")
        if eff == "Ambilight":
            self.light_hint.setText("Ambilight: Die Maus leuchtet in den Farben deines Bildschirms (Logo = Gesamtbild, "
                                    "Mausrad = oberer Rand, Leiste = einmal um den Bildschirmrand). Beim ersten Mal "
                                    "fragt KDE, welcher Bildschirm geteilt werden darf – „Merken“ anhaken.")
        elif eff == "Musik":
            self.light_hint.setText("Musik-Visualizer: Die Leiste zeigt die Lautstärke von dem, was gerade aus "
                                    "deinen Lautsprechern kommt, das Logo pulsiert mit dem Bass, das Mausrad mit "
                                    "den Höhen. Läuft nur, solange der Razer Manager läuft.")
        elif soft:
            self.light_hint.setText("Software-Effekt: wird vom Programm berechnet und läuft nur, solange der "
                                    "Razer Manager läuft (auch geschlossen im Hintergrund / Tray).")
        else:
            self.light_hint.setText("Hardware-Effekt: wird in der Maus gespeichert und läuft auch ohne Programm.")

    def _load_light(self):
        """Zustand aus den Einstellungen bzw. der Maus anzeigen."""
        self._loading_light = True
        try:
            if self.cfg["light_mode"] == "software":
                s = self.cfg["software_light"]
                self.effect_combo.setCurrentIndex(max(0, self.effect_combo.findData(s["effect"])))
                self.color1.set_color(s["color1"]); self.color2.set_color(s["color2"])
                self.speed.setValue(int(s["speed"])); self.bright.setValue(int(s["brightness"]))
                for z, cb in self.zone_boxes.items():
                    cb.setChecked(z in s.get("zones", [1, 4, 10]))
            elif self.mouse:
                hw = self.cfg["hardware_light"]
                z = next(iter(self.mouse.model.zones))
                e = self.mouse.get_effect(z) if not self.light.custom_active else {
                    "effect": hw["effect"], "color": hw["color"]}
                self.effect_combo.setCurrentIndex(max(0, self.effect_combo.findData(e["effect"])))
                self.color1.set_color(e["color"])
                self.speed.setValue(int(e.get("speed", hw.get("speed", 5))))
                b = round(self.mouse.get_brightness(z) * 100 / 255)
                self.bright.setValue(b)
                hw["brightness"] = b
        except (RazerError, OSError, StopIteration):
            pass
        finally:
            self._loading_light = False

    def _zones(self):
        return [z for z, cb in self.zone_boxes.items() if cb.isChecked()]

    def _soft_cfg(self) -> dict:
        return {"effect": self._current_effect(), "color1": list(self.color1.color),
                "color2": list(self.color2.color), "speed": self.speed.value(),
                "brightness": self.bright.value(), "zones": self._zones()}

    def _live_update(self, *_):
        """Farbe/Tempo/Helligkeit eines laufenden Software-Effekts sofort übernehmen."""
        if getattr(self, "_loading_light", False):
            return
        eff = self._current_effect()
        if self.cfg["light_mode"] == "software" and eff == self.cfg["software_light"]["effect"]:
            self.cfg["software_light"].update(self._soft_cfg())
            self.light.update_live(self._soft_cfg())
            self._save_timer.start(800)
        elif (self.cfg["light_mode"] == "hardware" and eff in ("Spektrum", "Welle")
              and eff == self.cfg["hardware_light"]["effect"]):
            # Hardware-Tempo: kurz warten, bis der Regler steht, dann einmal an die Maus schicken
            self._hw_speed_timer.start(400)

    def _stage_colors_changed(self, *_):
        sc = self.cfg["stage_colors"]
        sc["mode"] = self.stage_mode.currentData()
        sc["colors"] = [list(b.color) for b in self.stage_color_btns]
        sc["sniper"] = self.sniper_cb.isChecked()
        sc["sniper_color"] = list(self.sniper_color.color)
        settings.save(self.cfg)
        if self.mouse:
            stage, sniper, _ = self._live_stage()
            self.light.on_stage(stage, False)

    def _apply_light(self):
        if not self.mouse:
            return
        eff = self._current_effect()
        if eff in SOFT_EFFECTS:
            if not self.mouse.model.led_count:
                QMessageBox.information(self, "Hinweis", "Dieses Gerät unterstützt keine Software-Effekte.")
                return
            self.cfg["light_mode"] = "software"
            self.cfg["software_light"] = self._soft_cfg()
            settings.save(self.cfg)
            self.light.refresh()
            self._update_ambi_ui()
            if not settings.autostart_enabled():
                self.statusBar().showMessage("Tipp: Autostart im Reiter „Einstellungen“ einschalten, "
                                             "damit der Effekt nach dem Neustart weiterläuft.", 8000)
            return
        was_soft = self.cfg["light_mode"] == "software"
        self.light.stop_engine()
        zones = self._zones()
        for z in self.mouse.model.zones:
            # Abgewählte Zonen: aus, wenn vorher ein Software-Effekt lief (sonst unverändert lassen)
            if z in zones:
                self._guard(self.mouse.set_effect, z, eff, self.color1.color,
                            direction=self.direction.currentData(), speed=self.speed.value())
            elif was_soft:
                self._guard(self.mouse.set_effect, z, "Aus")
        self.light.custom_active = False
        self.cfg["light_mode"] = "hardware"
        self.cfg["hardware_light"] = {"effect": eff, "color": list(self.color1.color),
                                      "direction": self.direction.currentData(),
                                      "brightness": self.bright.value(), "speed": self.speed.value()}
        settings.save(self.cfg)
        self.light.refresh()   # Overlays (z. B. Stufenfarbe am Rad) brauchen ggf. die Nachbildung
        self._update_ambi_ui()

    def _apply_brightness(self):
        if self.cfg["light_mode"] == "software":
            self.cfg["software_light"]["brightness"] = self.bright.value()
            settings.save(self.cfg)
            return
        self.cfg["hardware_light"]["brightness"] = self.bright.value()
        settings.save(self.cfg)
        val = round(self.bright.value() * 255 / 100)
        for z in self._zones():
            self._guard(self.mouse.set_brightness, z, val)
        self.light.refresh()

    # --- Ambilight an/aus -------------------------------------------------------------
    def _ambilight_active(self) -> bool:
        return self.cfg["light_mode"] == "software" and self.cfg["software_light"].get("effect") == "Ambilight"

    def _set_ambilight(self, on: bool):
        on = bool(on)
        if on == self._ambilight_active():
            self._update_ambi_ui()
            return
        if on:
            # bisherigen Effekt merken, damit „Aus“ ihn zurückbringt
            self.cfg["light_before_ambilight"] = json.loads(json.dumps(
                {k: self.cfg[k] for k in ("light_mode", "hardware_light", "software_light")}))
            self.cfg["software_light"] = {**self.cfg["software_light"], "effect": "Ambilight"}
            self.cfg["light_mode"] = "software"
        else:
            before = self.cfg.pop("light_before_ambilight", None)
            if before and not (before["light_mode"] == "software"
                               and before["software_light"].get("effect") == "Ambilight"):
                self.cfg.update(before)
            else:
                self.cfg["light_mode"] = "hardware"
        settings.save(self.cfg)
        self.light.refresh()          # startet bzw. beendet die Bildschirmaufnahme sofort
        self._load_light()
        self._update_ambi_ui()
        if self.cfg["osd"]:
            self.notify("Ambilight an" if on else "Ambilight aus – Bildschirm wird nicht mehr geteilt")

    def _forget_ambilight(self):
        had = bool(self.cfg.pop("ambilight_token", None))
        settings.save(self.cfg)
        if self._ambilight_active():
            self._set_ambilight(False)
        self._update_ambi_ui()
        self.statusBar().showMessage("Ambilight-Freigabe vergessen – KDE fragt beim nächsten Einschalten wieder."
                                     if had else "Es war keine Freigabe gespeichert.", 6000)

    def _update_ambi_ui(self):
        if not hasattr(self, "ambi_status"):
            return
        on = self._ambilight_active()
        amb = self.light.ambi
        state = amb.state if (on and amb is not None) else "aus"
        token = bool(self.cfg.get("ambilight_token"))
        self.ambi_status.setText(
            f"Status: <b>{'läuft' if state == 'läuft' else state}</b>"
            + (" – der Bildschirm wird geteilt (KDE zeigt dazu ein Symbol in der Taskleiste)" if state == "läuft" else "")
            + f"<br>Freigabe gemerkt: <b>{'ja' if token else 'nein'}</b>"
            + (" – KDE fragt beim Einschalten nicht nach" if token else " – KDE fragt beim Einschalten"))
        self.ambi_btn.setText("Ausschalten" if on else "Einschalten")
        self.ambi_forget.setEnabled(token)
        if hasattr(self, "tray_ambi") and self.tray_ambi.isChecked() != on:
            self.tray_ambi.blockSignals(True); self.tray_ambi.setChecked(on); self.tray_ambi.blockSignals(False)

    # --- Benachrichtigungen ------------------------------------------------------------
    def _notify_cfg_changed(self, *_):
        nb = self.cfg["notify_blink"]
        nb["enabled"] = self.nb_cb.isChecked()
        nb["color"] = list(self.nb_color.color)
        nb["apps"] = self.nb_apps.text().strip()
        settings.save(self.cfg)
        self._start_notifywatch()

    def _start_notifywatch(self):
        want = self.cfg["notify_blink"]["enabled"]
        if want and not self.notifywatch and NotifyWatcher.available():
            self.notifywatch = NotifyWatcher()
            self.notifywatch.notified.connect(self._on_notification)
            self.notifywatch.start()
        elif not want and self.notifywatch:
            self.notifywatch.stop()
            self.notifywatch = None

    def _on_notification(self, app: str, summary: str):
        self._seen_apps = ([app] + [a for a in getattr(self, "_seen_apps", []) if a != app])[:5]
        self.nb_seen.setText("Zuletzt gemeldet: " + ", ".join(a or "?" for a in self._seen_apps))
        nb = self.cfg["notify_blink"]
        if not nb["enabled"] or "razer" in app.lower() or self.light.blackout:
            return
        allowed = [a.strip().lower() for a in nb.get("apps", "").split(",") if a.strip()]
        if allowed and not any(a in app.lower() for a in allowed):
            return
        self.light.blink(nb["color"], int(nb.get("times", 3)))

    @pyqtSlot(bool)
    def _on_lock(self, locked: bool):
        self._locked = bool(locked)
        if self.cfg["lock_off"] or not locked:
            self.light.set_blackout(bool(locked and self.cfg["lock_off"]))

    # --- Tab: Einstellungen -----------------------------------------------------------
    def _build_settings_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        lrow = QHBoxLayout()
        lrow.addWidget(QLabel("Sprache / Language:"))
        self.lang_combo = QComboBox()
        for label, key in (("Automatisch (Systemsprache)", "auto"), ("Deutsch", "de"), ("English", "en")):
            self.lang_combo.addItem(label, key)
        self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(self.cfg.get("language", "auto"))))
        self.lang_combo.currentIndexChanged.connect(self._language_changed)
        lrow.addWidget(self.lang_combo)
        lrow.addSpacing(20)
        lrow.addWidget(QLabel("Tastaturlayout (Tastennamen, Makros):"))
        self.kbd_combo = QComboBox()
        for label, key in (("Automatisch", "auto"), ("Deutsch (QWERTZ)", "de"), ("US (QWERTY)", "us")):
            self.kbd_combo.addItem(label, key)
        self.kbd_combo.setCurrentIndex(max(0, self.kbd_combo.findData(self.cfg.get("keyboard_layout", "auto"))))
        self.kbd_combo.currentIndexChanged.connect(self._layout_changed)
        lrow.addWidget(self.kbd_combo); lrow.addStretch()
        v.addLayout(lrow)
        self.cb_osd = QCheckBox("DPI-, Profil- und Scrollmodus-Wechsel auf dem Bildschirm einblenden")
        self.cb_autostart = QCheckBox("Beim Anmelden automatisch im Hintergrund starten")
        self.cb_tray = QCheckBox("Beim Schließen des Fensters im Hintergrund (Tray) weiterlaufen")
        self.cb_osd.setChecked(self.cfg["osd"])
        self.cb_autostart.setChecked(settings.autostart_enabled())
        self.cb_tray.setChecked(self.cfg["close_to_tray"])
        self.cb_osd.toggled.connect(lambda on: self._set_cfg("osd", on))
        self.cb_tray.toggled.connect(lambda on: self._set_cfg("close_to_tray", on))
        self.cb_autostart.toggled.connect(settings.set_autostart)
        for cb in (self.cb_osd, self.cb_autostart, self.cb_tray):
            v.addWidget(cb)
        lrn = QGroupBox("Andere Razer-Maus")
        lrl = QHBoxLayout(lrn)
        lrl.addWidget(QLabel("Eine Maus, die der Razer Manager noch nicht kennt, kannst du selbst anlernen."))
        lbtn = QPushButton("Lernmodus starten …"); lbtn.clicked.connect(self._learn)
        lrl.addStretch(); lrl.addWidget(lbtn)
        v.addWidget(lrn)
        test = QPushButton("Einblendung testen")
        test.clicked.connect(lambda: self.notify(self.live_dpi.text()))
        v.addWidget(test, 0, Qt.AlignmentFlag.AlignLeft)
        hint = QLabel("Die Einblendung und Software-Lichteffekte brauchen das laufende Programm. Tasten, "
                      "DPI-Stufen und Hardware-Effekte sind in der Maus gespeichert und funktionieren immer.\n\n"
                      "Beenden: Rechtsklick auf das Maus-Symbol in der Taskleiste → „Beenden“.")
        hint.setWordWrap(True); hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        v.addStretch()
        self.tabs.addTab(w, "Einstellungen")

    def _learn(self):
        from .learn import LearnWizard
        LearnWizard(self).exec()

    def pause_for_learning(self, on: bool):
        """Während der Lernmodus Tasten benennt, keine PC-Aktionen auslösen."""
        if on:
            self._stop_keywatch()
        else:
            self._start_keywatch()

    def _set_wiggler(self, on: bool):
        self.cfg["wiggler"]["enabled"] = bool(on)
        settings.save(self.cfg)
        for w in (self.wiggle_cb, self.tray_wiggle):
            if w.isChecked() != bool(on):
                w.blockSignals(True); w.setChecked(bool(on)); w.blockSignals(False)
        if on:
            self._last_wiggle = 0.0
            self._wiggle_since = time.monotonic()
            if self.cfg["osd"]:
                self.notify("Maus-Wiggler an")
        elif self.cfg["osd"] and getattr(self, "_wiggle_since", None):
            self.notify("Maus-Wiggler aus")
        self._update_wiggle_indicator()

    def _wiggle_until(self):
        mins = int(self.cfg["wiggler"].get("auto_off_min", 0))
        since = getattr(self, "_wiggle_since", None)
        if not mins or since is None:
            return None
        return datetime.datetime.now() + datetime.timedelta(seconds=since + mins * 60 - time.monotonic())

    def _set_tray_tip(self, text: str):
        self.tray.setToolTip(text)
        self._update_wiggle_indicator()

    def _update_wiggle_indicator(self):
        """Tray zeigt deutlich, dass der Wiggler läuft (der PC sperrt sich dann nicht selbst)."""
        if not hasattr(self, "tray"):
            return
        on = self.cfg["wiggler"]["enabled"]
        icon = "system-suspend-inhibited" if QIcon.hasThemeIcon("system-suspend-inhibited") else "dialog-warning"
        self.tray.setIcon(QIcon.fromTheme(icon if on else "input-mouse"))
        until = self._wiggle_until()
        txt = "Maus-Wiggler (wach halten)"
        if on:
            txt += f" – aktiv bis {until:%H:%M}" if until else " – aktiv"
        self.tray_wiggle.setText(txt)
        tip = self.tray.toolTip().split("\n⚠")[0]
        self.tray.setToolTip(tip + (f"\n⚠ Maus-Wiggler aktiv – PC sperrt sich nicht selbst"
                                    + (f" (aus um {until:%H:%M})" if until else "") if on else ""))

    def _wiggle_tick(self):
        wg = self.cfg["wiggler"]
        if not wg["enabled"]:
            return
        now = time.monotonic()
        mins = int(wg.get("auto_off_min", 0))
        if mins and now - getattr(self, "_wiggle_since", now) >= mins * 60:
            self._set_wiggler(False)
            self.tray.showMessage("Maus-Wiggler automatisch aus", f"Nach {mins} Minuten ausgeschaltet – "
                                  "die Bildschirmsperre funktioniert wieder normal.", QIcon.fromTheme("input-mouse"), 6000)
            return
        if self.light.blackout or getattr(self, "_locked", False):
            return                                   # gesperrt: nicht wackeln
        if self._rec is not None or (self._player and self._player.is_alive()):
            return                                   # Aufnahme oder Wiedergabe läuft gerade
        last_use = self.reader.last_activity if self.reader else 0.0
        iv = int(wg["interval"])
        idle_ok = (now - last_use >= iv) if wg.get("only_idle", True) else True
        if idle_ok and now - getattr(self, "_last_wiggle", 0.0) >= iv:
            self._last_wiggle = now
            self._wiggle_play()

    def _set_cfg(self, key, value):
        self.cfg[key] = value
        settings.save(self.cfg)

    def _language_changed(self, *_):
        self._set_cfg("language", self.lang_combo.currentData())
        if QMessageBox.question(self, "Neustart nötig", "Die Sprache wird nach einem Neustart des Programms "
                                "übernommen. Jetzt neu starten?") == QMessageBox.StandardButton.Yes:
            self._restart()

    def _layout_changed(self, *_):
        self._set_cfg("keyboard_layout", self.kbd_combo.currentData())
        if QMessageBox.question(self, "Neustart nötig", "Das Tastaturlayout wird nach einem Neustart des "
                                "Programms übernommen. Jetzt neu starten?") == QMessageBox.StandardButton.Yes:
            self._restart()

    def _restart(self):
        """Programm neu starten (z. B. nach Sprachwechsel)."""
        self.light.shutdown()
        self._save_stats()
        self.appwatch.stop()
        args = [a for a in sys.argv[1:] if a != "--tray"]
        os.execv(sys.executable, [sys.executable, "-m", "razer_manager"] + args)

    # --- Tab: Wiggler ------------------------------------------------------------------
    def _wg_set(self, key, value):
        self.cfg["wiggler"][key] = value
        settings.save(self.cfg)
        self._sync_wiggler_ui()

    def _build_wiggler_tab(self):
        wg = self.cfg["wiggler"]
        w = QWidget(); v = QVBoxLayout(w)
        top = QHBoxLayout()
        self.wiggle_cb = QCheckBox("Maus-Wiggler aktiv")
        f = self.wiggle_cb.font(); f.setBold(True); self.wiggle_cb.setFont(f)
        self.wiggle_cb.setChecked(wg["enabled"])
        self.wiggle_cb.toggled.connect(self._set_wiggler)
        top.addWidget(self.wiggle_cb); top.addStretch()
        v.addLayout(top)

        mbox = QGroupBox("Bewegung"); mf = QFormLayout(mbox)
        self.wiggle_mode = QComboBox()
        for key, label in wiggler.MODES.items():
            self.wiggle_mode.addItem(label, key)
        self.wiggle_mode.setCurrentIndex(max(0, self.wiggle_mode.findData(wg.get("mode", "invisible"))))
        self.wiggle_mode.currentIndexChanged.connect(lambda _i: self._wg_set("mode", self.wiggle_mode.currentData()))
        self.wiggle_size = QSpinBox(); self.wiggle_size.setRange(5, 400); self.wiggle_size.setSuffix(" Pixel")
        self.wiggle_size.setValue(int(wg.get("size", 40)))
        self.wiggle_size.valueChanged.connect(lambda val: self._wg_set("size", val))
        self.wiggle_speed = QComboBox()
        for label, val in (("halb so schnell", 0.5), ("normal", 1.0), ("doppelt so schnell", 2.0)):
            self.wiggle_speed.addItem(label, val)
        self.wiggle_speed.setCurrentIndex(max(0, self.wiggle_speed.findData(float(wg.get("speed", 1.0)))))
        self.wiggle_speed.currentIndexChanged.connect(lambda _i: self._wg_set("speed", self.wiggle_speed.currentData()))
        mf.addRow("Art:", self.wiggle_mode)
        mf.addRow("Größe (Kreis/Zickzack):", self.wiggle_size)
        mf.addRow("Abspielgeschwindigkeit:", self.wiggle_speed)
        test = QPushButton("▶ Jetzt einmal abspielen"); test.clicked.connect(lambda: self._wiggle_play(manual=True))
        mf.addRow(test)
        v.addWidget(mbox)

        tbox = QGroupBox("Zeitplan"); tf = QFormLayout(tbox)
        self.wiggle_iv = QSpinBox(); self.wiggle_iv.setRange(5, 3600); self.wiggle_iv.setSuffix(" s")
        self.wiggle_iv.setValue(int(wg["interval"]))
        self.wiggle_iv.valueChanged.connect(lambda val: self._wg_set("interval", val))
        self.wiggle_idle = QCheckBox("nur, wenn die Maus so lange nicht benutzt wurde")
        self.wiggle_idle.setChecked(bool(wg.get("only_idle", True)))
        self.wiggle_idle.toggled.connect(lambda on: self._wg_set("only_idle", on))
        self.wiggle_off = QSpinBox(); self.wiggle_off.setRange(0, 1440); self.wiggle_off.setSingleStep(30)
        self.wiggle_off.setSuffix(" min"); self.wiggle_off.setSpecialValueText("nie")
        self.wiggle_off.setValue(int(wg.get("auto_off_min", 120)))
        self.wiggle_off.valueChanged.connect(lambda val: (self._wg_set("auto_off_min", val), self._update_wiggle_indicator()))
        tf.addRow("Abspielen alle:", self.wiggle_iv)
        tf.addRow("", self.wiggle_idle)
        tf.addRow("Automatisch ausschalten nach:", self.wiggle_off)
        v.addWidget(tbox)

        rbox = QGroupBox("Eigene Bewegung aufnehmen"); rl = QVBoxLayout(rbox)
        rrow = QHBoxLayout()
        rrow.addWidget(QLabel("Dauer:"))
        self.rec_secs = QSpinBox(); self.rec_secs.setRange(1, 120); self.rec_secs.setSuffix(" s")
        self.rec_secs.setValue(int(wg.get("rec_seconds", 10)))
        self.rec_secs.valueChanged.connect(lambda val: self._wg_set("rec_seconds", val))
        rrow.addWidget(self.rec_secs)
        self.rec_wheel = QCheckBox("Mausrad mit aufnehmen"); self.rec_wheel.setChecked(bool(wg.get("rec_wheel", True)))
        self.rec_wheel.toggled.connect(lambda on: self._wg_set("rec_wheel", on))
        self.rec_clicks = QCheckBox("Klicks mit aufnehmen"); self.rec_clicks.setChecked(bool(wg.get("rec_clicks", False)))
        self.rec_clicks.toggled.connect(lambda on: self._wg_set("rec_clicks", on))
        rrow.addWidget(self.rec_wheel); rrow.addWidget(self.rec_clicks); rrow.addStretch()
        rl.addLayout(rrow)
        brow = QHBoxLayout()
        self.rec_btn = QPushButton("⏺ Aufnahme starten (nach 3 s Countdown)")
        self.rec_btn.clicked.connect(self._wiggle_record_toggle)
        brow.addWidget(self.rec_btn); brow.addStretch()
        rl.addLayout(brow)
        self.rec_info = QLabel(""); self.rec_info.setWordWrap(True)
        rl.addWidget(self.rec_info)
        rwarn = QLabel("Klicks werden beim Abspielen wirklich ausgeführt – dort, wo der Mauszeiger dann gerade ist. "
                       "Nur einschalten, wenn du weißt, was du tust.")
        rwarn.setWordWrap(True); rwarn.setStyleSheet("color: #b05000")
        rl.addWidget(rwarn)
        v.addWidget(rbox)

        wh = QLabel("Bewegst du die echte Maus während des Abspielens, bricht die Wiedergabe sofort ab.\n"
                    "⚠ Solange der Wiggler läuft, sperrt sich der PC nicht von selbst – vor dem Weggehen mit "
                    "Super+L sperren. Bei gesperrtem Bildschirm pausiert er. Alles auch im Tray-Menü.")
        wh.setWordWrap(True); wh.setStyleSheet("color: gray")
        v.addWidget(wh)
        v.addStretch()
        self.tabs.addTab(w, "Wiggler")
        self._rec = None
        self._player = None
        self._sync_wiggler_ui()

    def _sync_wiggler_ui(self):
        """Reiter und Tray-Menü auf den aktuellen Stand bringen."""
        if not hasattr(self, "wiggle_mode"):
            return
        wg = self.cfg["wiggler"]
        self.wiggle_size.setEnabled(wg.get("mode") in ("circle", "zigzag"))
        self.rec_info.setText(wiggler.describe_recording(wiggler.load_recording()))
        if hasattr(self, "tray_wg_modes"):
            for act in self.tray_wg_modes.actions():
                act.setChecked(act.data() == wg.get("mode", "invisible"))
            for act in self.tray_wg_iv.actions():
                act.setChecked(act.data() == int(wg["interval"]))
            for act in self.tray_wg_off.actions():
                act.setChecked(act.data() == int(wg.get("auto_off_min", 0)))

    def _wiggle_events(self) -> list:
        wg = self.cfg["wiggler"]
        mode = wg.get("mode", "invisible")
        if mode == "recording":
            ev = wiggler.load_recording()
            return ev or wiggler.pattern("invisible")
        return wiggler.pattern(mode, int(wg.get("size", 40)))

    def _wiggle_play(self, manual: bool = False):
        if self._player and self._player.is_alive():
            return
        if self.cfg["wiggler"].get("mode") == "recording" and not wiggler.load_recording():
            self.statusBar().showMessage("Noch keine Aufnahme vorhanden – es wird unsichtbar gewackelt.", 5000)
        start = time.monotonic() + (0.6 if manual else 0.0)     # manuell: Klick auf den Knopf nicht als Abbruch werten
        reader = self.reader
        abort = (lambda: reader is not None and reader.last_activity > start) if not manual else \
            (lambda: reader is not None and time.monotonic() > start and reader.last_activity > start)
        self._player = wiggler.Player(self._wiggle_events(), abort, float(self.cfg["wiggler"].get("speed", 1.0)))
        self._player.start()

    def _wiggle_record_toggle(self):
        if self._rec is not None:            # läuft schon -> vorzeitig beenden
            self._wiggle_record_stop(early=True)
            return
        if not self.reader:
            QMessageBox.information(self, "Hinweis", "Die Maus ist nicht verbunden.")
            return
        wg = self.cfg["wiggler"]
        self._rec_countdown = 3
        self.rec_btn.setText("⏹ Aufnahme abbrechen / beenden")
        self.tray_wg_rec.setText("⏹ Aufnahme beenden")

        def tick():
            if self._rec_countdown > 0:
                self.notify(f"Aufnahme startet in {self._rec_countdown} …", "media-record")
                self._rec_countdown -= 1
                QTimer.singleShot(1000, tick)
                return
            self._rec = wiggler.Recorder(bool(wg.get("rec_clicks")), bool(wg.get("rec_wheel", True)))
            self.reader.tap = self._rec.feed
            self.notify(f"Aufnahme läuft – {int(wg.get('rec_seconds', 10))} s", "media-record")
            self._rec_timer = QTimer(self); self._rec_timer.setSingleShot(True)
            self._rec_timer.timeout.connect(lambda: self._wiggle_record_stop(early=False))
            self._rec_timer.start(int(wg.get("rec_seconds", 10)) * 1000)
        self._rec = False                    # Countdown läuft
        tick()

    def _wiggle_record_stop(self, early: bool):
        rec = self._rec
        self._rec = None
        if self.reader:
            self.reader.tap = None
        if getattr(self, "_rec_timer", None):
            self._rec_timer.stop()
        self.rec_btn.setText("⏺ Aufnahme starten (nach 3 s Countdown)")
        self.tray_wg_rec.setText("⏺ Bewegung aufnehmen …")
        if not rec:                          # im Countdown abgebrochen
            self._rec_countdown = 0
            self.notify("Aufnahme abgebrochen", "media-record")
            return
        # beim vorzeitigen Beenden die Bewegung zum Knopf/Tray (letzte 1,5 s) abschneiden
        events = rec.finish(trim_end_ms=1500 if early else 0)
        if not events:
            self.notify("Keine Bewegung aufgenommen", "media-record")
            return
        wiggler.save_recording(events)
        self._wg_set("mode", "recording")
        self.wiggle_mode.setCurrentIndex(self.wiggle_mode.findData("recording"))
        self.notify("Aufnahme gespeichert – " + wiggler.describe_recording(events), "media-record")

    # --- Tab: Automatik (Profil pro Programm) ---------------------------------------
    OWN_APPS = {"", "razer-manager", "python3", "razer_manager", "org.kde.plasmashell", "plasmashell",
                "org.kde.krunner", "krunner", "kwin_wayland", "org.kde.spectacle"}

    def _build_auto_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        ac = self.cfg["auto_profiles"]
        self.auto_cb = QCheckBox("Profil automatisch je nach aktivem Programm laden")
        self.auto_cb.setChecked(ac["enabled"])
        self.auto_cb.toggled.connect(self._auto_toggled)
        v.addWidget(self.auto_cb)
        self.auto_status = QLabel("")
        self.auto_status.setWordWrap(True)
        v.addWidget(self.auto_status)
        self.auto_table = QTableWidget(0, 5)
        self.auto_table.setHorizontalHeaderLabels(["Programm", "Zuletzt gesehener Fenstertitel", "Profil",
                                                   "Licht", "Farbe"])
        self.auto_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.auto_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (2, 3, 4):
            self.auto_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.auto_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.auto_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.addWidget(self.auto_table, 1)
        row = QHBoxLayout()
        self.auto_add_btn = QPushButton("＋ Zuletzt benutztes Programm hinzufügen")
        self.auto_add_btn.clicked.connect(self._auto_add_last)
        manual = QPushButton("Von Hand eintragen …")
        manual.clicked.connect(self._auto_add_manual)
        remove = QPushButton("Entfernen")
        remove.clicked.connect(self._auto_remove)
        row.addWidget(self.auto_add_btn); row.addWidget(manual); row.addWidget(remove); row.addStretch()
        v.addLayout(row)
        hint = QLabel("So geht's: Programm (z. B. ein Spiel) kurz anklicken, dann hierher wechseln und "
                      "„Zuletzt benutztes Programm hinzufügen“. Rechts das Profil wählen. Die Profile selbst "
                      "(DPI-Stufen, Tasten, Scrollrad) stellst du oben über „Profil bearbeiten“ ein.\n"
                      "Alle anderen Programme nutzen das Profil, das an der Maus eingestellt ist.")
        hint.setWordWrap(True); hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        self.tabs.addTab(w, "Automatik")
        self._fill_auto_table()

    def _fill_auto_table(self):
        rules = self.cfg["auto_profiles"]["rules"]
        self.auto_table.setRowCount(len(rules))
        for r, rule in enumerate(rules):
            self.auto_table.setItem(r, 0, QTableWidgetItem(rule["app"]))
            self.auto_table.setItem(r, 1, QTableWidgetItem(rule.get("title", "")))
            combo = QComboBox()
            for p in range(1, 6):
                combo.addItem(f"Profil {p}", p)
            combo.setCurrentIndex(int(rule.get("profile", 1)) - 1)
            combo.currentIndexChanged.connect(lambda _i, r=r, c=combo: self._auto_rule_profile(r, c.currentData()))
            self.auto_table.setCellWidget(r, 2, combo)
            light = rule.get("light") or {}
            lc = QComboBox()
            lc.addItem("unverändert", None)
            lc.addItem("dem Programm überlassen", "__program__")
            for name in HW_EFFECTS + SOFT_EFFECTS:
                if name == "Musik" and not audio.available():
                    continue
                lc.addItem(name, name)
            lc.setCurrentIndex(max(0, lc.findData(light.get("effect"))))
            col = ColorButton(tuple(light.get("color1", (255, 0, 0)))); col.setFixedWidth(60)
            lc.currentIndexChanged.connect(lambda _i, r=r, c=lc, b=col: self._auto_rule_light(r, c.currentData(), b.color))
            col.colorChanged.connect(lambda r=r, c=lc, b=col: self._auto_rule_light(r, c.currentData(), b.color))
            self.auto_table.setCellWidget(r, 3, lc)
            self.auto_table.setCellWidget(r, 4, col)

    def _save_rules(self):
        settings.save(self.cfg)
        self._fill_auto_table()
        if self.cfg["auto_profiles"]["enabled"]:
            self._apply_auto()

    def _auto_rule_light(self, row: int, effect, color):
        rule = self.cfg["auto_profiles"]["rules"][row]
        rule["light"] = {"effect": effect, "color1": list(color),
                         "color2": self.cfg["software_light"].get("color2", [0, 0, 255])} if effect else None
        settings.save(self.cfg)
        if self.cfg["auto_profiles"]["enabled"]:
            self._apply_auto()

    def _auto_rule_profile(self, row: int, profile: int):
        self.cfg["auto_profiles"]["rules"][row]["profile"] = profile
        settings.save(self.cfg)
        if self.cfg["auto_profiles"]["enabled"]:
            self._apply_auto()

    def _auto_add(self, app: str, title: str = ""):
        app = app.strip()
        if not app:
            return
        rules = self.cfg["auto_profiles"]["rules"]
        if any(r["app"] == app for r in rules):
            QMessageBox.information(self, "Hinweis", f"„{app}“ steht schon in der Liste.")
            return
        rules.append({"app": app, "title": title[:80], "profile": 2 if self.active == 1 else 1})
        self._save_rules()

    def _auto_add_last(self):
        app, title = self.last_foreign_app
        if not app:
            QMessageBox.information(self, "Hinweis", "Noch kein anderes Programm erkannt. Klicke kurz in das "
                                    "gewünschte Programm und wechsle dann hierher zurück.")
            return
        self._auto_add(app, title)

    def _auto_add_manual(self):
        app, ok = QInputDialog.getText(self, "Programm eintragen",
                                       "Programmkennung (KWin-Fensterklasse), z. B. org.qgis.qgis oder steam_app_730:")
        if ok:
            self._auto_add(app)

    def _auto_remove(self):
        rows = sorted({i.row() for i in self.auto_table.selectedIndexes()}, reverse=True)
        for r in rows:
            del self.cfg["auto_profiles"]["rules"][r]
        if rows:
            self._save_rules()

    def _auto_toggled(self, on: bool):
        self.cfg["auto_profiles"]["enabled"] = on
        settings.save(self.cfg)
        if on:
            self._apply_auto()
        else:
            self.light.set_override(None)
            if self.live_profile and self.live_profile != self.active and self.mouse:
                self._load_profile_live(self.active, "")
        self._update_auto_status()

    def _on_window(self, app: str, title: str):
        if app in self.OWN_APPS:
            return
        self.current_app = (app, title)
        self.last_foreign_app = (app, title)
        self.auto_add_btn.setText(f"＋ „{app}“ hinzufügen")
        # zuletzt gesehenen Titel in der Liste aktualisieren
        for r, rule in enumerate(self.cfg["auto_profiles"]["rules"]):
            if rule["app"] == app and title:
                rule["title"] = title[:80]
                item = self.auto_table.item(r, 1)
                if item:
                    item.setText(rule["title"])
        if self.cfg["auto_profiles"]["enabled"]:
            self.auto_timer.start(400)   # kurz warten, damit schnelles Alt-Tab nicht ständig umschaltet
        self._update_auto_status()

    def _current_rule(self) -> dict | None:
        app = self.current_app[0]
        return next((r for r in self.cfg["auto_profiles"]["rules"] if r["app"] == app), None)

    def _wanted_profile(self) -> tuple[int, str]:
        rule = self._current_rule()
        return (int(rule["profile"]), rule["app"]) if rule else (self.active, "")

    def _apply_auto(self):
        if not self.mouse or not self.cfg["auto_profiles"]["enabled"]:
            return
        rule = self._current_rule()
        self.light.set_override(rule.get("light") if rule else None)
        target, app = self._wanted_profile()
        if target != self._live():
            self._load_profile_live(target, app)

    def _load_profile_live(self, profile: int, app: str):
        mouse = self.mouse
        self.live_profile = profile       # sofort setzen, damit nichts doppelt startet

        def work():
            try:
                mouse.apply_profile_live(profile)
                self.profileApplied.emit(profile, app, "")
            except (RazerError, OSError) as e:
                self.profileApplied.emit(profile, app, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _profile_applied(self, profile: int, app: str, error: str):
        if error:
            self.statusBar().showMessage(f"Profil {profile} konnte nicht geladen werden: {error}", 6000)
            self.live_profile = None
            return
        if profile == self.active:
            self.live_profile = None
        stage, sniper, st = self._live_stage()
        self.light.on_stage(stage, False)
        if st and stage:
            self.live_dpi.setText(f"{st.stages[stage - 1][0]} DPI")
        if self.edit_profile == profile:
            self.load_profile()
        if self.cfg["osd"]:
            self.notify(f"Profil {profile}" + (f" – {app}" if app else ""))
        self._update_auto_status()

    def _update_auto_status(self):
        if not hasattr(self, "auto_status"):
            return
        app, title = self.current_app
        txt = f"Aktives Programm: <b>{app or '–'}</b>"
        if self.cfg["auto_profiles"]["enabled"]:
            txt += f"  ·  Live geladen: <b>Profil {self._live()}</b>"
            if self.live_profile and self.live_profile != self.active:
                txt += f" (Automatik; an der Maus eingestellt: Profil {self.active})"
        elif self.appwatch.running:
            txt += "  ·  Automatik ist aus"
        self.auto_status.setText(txt)

    # --- Tab: Statistik -----------------------------------------------------------
    def _build_stats_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        self.stats_cb = QCheckBox("Klicks, Mausrad und Strecke mitzählen")
        self.stats_cb.setChecked(self.cfg["stats"])
        self.stats_cb.toggled.connect(self._stats_toggled)
        v.addWidget(self.stats_cb)
        grid = QHBoxLayout()
        self.stats_today = QLabel(); self.stats_total = QLabel()
        for title, lbl in (("Heute", self.stats_today), ("Insgesamt", self.stats_total)):
            box = QGroupBox(title); bl = QVBoxLayout(box)
            lbl.setTextFormat(Qt.TextFormat.RichText)
            bl.addWidget(lbl)
            grid.addWidget(box)
        v.addLayout(grid)
        v.addWidget(QLabel("<b>Letzte 7 Tage</b>"))
        self.stats_table = QTableWidget(0, 4)
        self.stats_table.setHorizontalHeaderLabels(["Tag", "Klicks", "Mausrad-Rasten", "Strecke"])
        self.stats_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.stats_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stats_table.verticalHeader().setVisible(False)
        v.addWidget(self.stats_table, 1)
        dbox = QGroupBox("Diagnose")
        dl = QVBoxLayout(dbox)
        self.chatter_lbl = QLabel(); self.chatter_lbl.setWordWrap(True)
        dl.addWidget(self.chatter_lbl)
        self.chatter_cb = QCheckBox("Warnen, wenn eine Maustaste ungewollte Doppelklicks auslöst")
        self.chatter_cb.setChecked(self.cfg["chatter_warn"])
        self.chatter_cb.toggled.connect(lambda on: self._set_cfg("chatter_warn", on))
        dl.addWidget(self.chatter_cb)
        prow = QHBoxLayout()
        ptest = QPushButton("Abfrageraten- und Sensor-Test …")
        ptest.clicked.connect(self._poll_test)
        prow.addWidget(ptest); prow.addStretch()
        dl.addLayout(prow)
        v.addWidget(dbox)
        row = QHBoxLayout()
        reset = QPushButton("Statistik zurücksetzen")
        reset.clicked.connect(self._stats_reset)
        row.addStretch(); row.addWidget(reset)
        v.addLayout(row)
        hint = QLabel("Gezählt wird nur, solange der Razer Manager läuft. Die Strecke wird aus den "
                      "Mausbewegungen und der aktuellen DPI berechnet.")
        hint.setWordWrap(True); hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        self.stats_tab = w
        self.tabs.addTab(w, "Statistik")
        self._refresh_stats_view(force=True)

    @staticmethod
    def _fmt_dist(m: float) -> str:
        txt = f"{m / 1000:.2f} km" if m >= 1000 else f"{m:.1f} m"
        return txt if i18n.language() == "en" else txt.replace(".", ",")

    def _stats_html(self, d: dict) -> str:
        c = d["clicks"]
        total = sum(c.values())
        rows = "".join(f"<tr><td>{n}</td><td align='right'>{c.get(n, 0):,}</td></tr>" for n in BUTTON_NAMES)
        return (f"<p style='font-size:15pt'><b>{total:,}</b> Klicks · <b>{{DIST}}</b></p>"
                f"<table cellspacing='4'>{rows}"
                f"<tr><td>Mausrad-Rasten</td><td align='right'>{d['wheel']:,}</td></tr>"
                f"<tr><td>Rad gekippt</td><td align='right'>{d.get('tilt', 0):,}</td></tr>"
                f"<tr><td>DPI-Wechsel</td><td align='right'>{d.get('dpi_changes', 0):,}</td></tr></table>"
                ).replace(",", "." if i18n.language() == "de" else ",").replace("{DIST}", self._fmt_dist(d["distance_m"]))

    def _refresh_stats_view(self, force=False):
        if not hasattr(self, "stats_tab") or (not force and self.tabs.currentWidget() is not self.stats_tab):
            return
        with self.stats.lock:
            today = json.loads(json.dumps(self.stats.day()))
            days = sorted(self.stats.days.items(), reverse=True)[:7]
            days = [(k, json.loads(json.dumps(d))) for k, d in days]
        self.stats_today.setText(self._stats_html(today))
        self.stats_total.setText(self._stats_html(self.stats.totals()))
        ct, ctot = today.get("chatter", {}), self.stats.totals().get("chatter", {})
        self.chatter_lbl.setText(
            "Ungewollte Doppelklicks (Schalter prellt, Abstand unter 25 ms) – heute / insgesamt: " +
            ", ".join(f"{n} {ct.get(n, 0)} / {ctot.get(n, 0)}" for n in BUTTON_NAMES[:3]))
        self.stats_table.setRowCount(len(days))
        for r, (date, d) in enumerate(days):
            y, mo, da = date.split("-")
            sep = "." if i18n.language() == "de" else ","
            vals = [f"{da}.{mo}.{y}" if i18n.language() == "de" else f"{y}-{mo}-{da}",
                    f"{sum(d.get('clicks', {}).values()):,}".replace(",", sep),
                    f"{d.get('wheel', 0):,}".replace(",", sep), self._fmt_dist(d.get("distance_m", 0))]
            for col, val in enumerate(vals):
                self.stats_table.setItem(r, col, QTableWidgetItem(val))

    def _on_chatter(self, button: str, ms: float):
        if not self.cfg["chatter_warn"]:
            return
        with self.stats.lock:
            n = self.stats.day()["chatter"].get(button, 0)
        key = (button, datetime.date.today())
        if n >= 3 and key not in self._chatter_warned:
            self._chatter_warned.add(key)
            self.tray.showMessage("Maustaste prellt?",
                                  f"{button}: heute {n} ungewollte Doppelklicks erkannt (zuletzt {ms:.0f} ms Abstand). "
                                  "Das kann ein verschlissener Schalter sein – Details im Reiter Statistik.",
                                  QIcon.fromTheme("dialog-warning"), 8000)

    def _poll_test(self):
        if not self.found or not self.found.mouse:
            return
        dlg = QDialog(self); dlg.setWindowTitle("Abfrageraten- und Sensor-Test")
        lay = QVBoxLayout(dlg)
        info = QLabel("Klicke auf „Start“ und bewege die Maus dann 5 Sekunden lang zügig und gleichmäßig "
                      "im Kreis."); info.setWordWrap(True)
        lay.addWidget(info)
        bar = QProgressBar(); bar.setRange(0, 100); lay.addWidget(bar)
        result = QLabel(""); result.setWordWrap(True); result.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse); lay.addWidget(result)
        btns = QHBoxLayout(); start = QPushButton("Start"); close = QPushButton("Schließen")
        btns.addStretch(); btns.addWidget(start); btns.addWidget(close); lay.addLayout(btns)
        close.clicked.connect(dlg.accept)
        dlg.resize(480, 260)
        progress = {"v": 0.0}
        timer = QTimer(dlg); timer.timeout.connect(lambda: bar.setValue(int(progress["v"] * 100)))
        hz = self.poll_combo.currentData() or 1000

        def done(res):
            timer.stop(); bar.setValue(100); start.setEnabled(True)
            result.setText(polltest.verdict(res, hz))
            try:
                self.pollResult.disconnect(done)
            except TypeError:
                pass

        def go():
            start.setEnabled(False); result.setText("Messung läuft – Maus bewegen!"); timer.start(100)
            self.pollResult.connect(done)
            path = self.found.mouse
            threading.Thread(target=lambda: self.pollResult.emit(
                polltest.measure(path, 5.0, lambda v: progress.__setitem__("v", v))), daemon=True).start()
        start.clicked.connect(go)
        dlg.exec()

    def _stats_toggled(self, on: bool):
        self._set_cfg("stats", on)
        self._start_reader()

    def _stats_reset(self):
        if QMessageBox.question(self, "Zurücksetzen", "Die gesamte Statistik löschen?") == \
                QMessageBox.StandardButton.Yes:
            self.stats.reset()
            self._refresh_stats_view(force=True)

    def _save_stats(self):
        if self.cfg["stats"]:
            try:
                self.stats.save()
            except OSError:
                pass

    def _start_reader(self):
        """Mitleser für Klicks (Statistik + Reaktiv-Effekt)."""
        self._stop_reader()
        if not self.found or not self.found.mouse:
            return
        self.reader = MouseReader(self.found.mouse, self.stats if self.cfg["stats"] else None,
                                  on_click=self.light.click, on_chatter=self.chatterDetected.emit)
        try:
            self.reader.dpi = self.mouse.get_dpi()[0]
        except (RazerError, OSError, AttributeError):
            pass
        self.reader.start()

    def _stop_reader(self):
        if self.reader:
            self.reader.stop()
            self.reader = None

    # --- Tab: Sicherung -------------------------------------------------------------
    def _build_backup_tab(self):
        w = QWidget(); v = QVBoxLayout(w)
        lbl = QLabel("Sichert DPI-Stufen, Tastenbelegung und Scrollrad-Einstellungen aller 5 Profile in "
                     "eine Datei bzw. spielt sie zurück.\n\nBeim ersten Verbinden wird automatisch eine "
                     f"Sicherung des Originalzustands angelegt in:\n{os.path.join(CONFIG_DIR, 'backups')}")
        lbl.setWordWrap(True)
        v.addWidget(lbl)
        pbox = QGroupBox("Einzelnes Profil teilen")
        pl = QVBoxLayout(pbox)
        pl.addWidget(QLabel("Exportiert das oben gewählte Profil (DPI-Stufen, Tasten inkl. PC-Aktionen und Makros, "
                            "Scrollrad, DPI-Farben, Licht) als Datei – z. B. „mein CS2-Profil“ – oder lädt eine "
                            "solche Datei in das gewählte Profil."))
        prow = QHBoxLayout()
        pexp = QPushButton("⬆ Profil exportieren …"); pexp.clicked.connect(self._export_profile)
        pimp = QPushButton("⬇ Profil importieren …"); pimp.clicked.connect(self._import_profile)
        prow.addWidget(pexp); prow.addWidget(pimp); prow.addStretch()
        pl.addLayout(prow)
        v.addWidget(pbox)
        row = QHBoxLayout()
        save = QPushButton("💾 Sicherung speichern …"); save.clicked.connect(self._save_backup)
        load = QPushButton("📂 Sicherung wiederherstellen …"); load.clicked.connect(self._load_backup)
        row.addWidget(save); row.addWidget(load); row.addStretch()
        v.addLayout(row)
        v.addStretch()
        self.tabs.addTab(w, "Sicherung")

    # --- Einzelnes Profil exportieren / importieren ----------------------------------
    def _export_profile(self):
        m, p = self.mouse, self.edit_profile
        name, ok = QInputDialog.getText(self, "Profil exportieren", "Name für das Profil:", text=f"Profil {p}")
        if not ok:
            return
        try:
            st = m.get_stages(p)
            buttons = {f"{b.id:#04x}": m.get_button(p, b.id).encode().hex() for b in m.model.buttons}
            pcs = {}
            for hexa in buttons.values():
                sk = self._slot_of(Action.decode(bytes.fromhex(hexa)))
                if sk and sk in self.cfg["pc_actions"]:
                    pcs[sk] = self.cfg["pc_actions"][sk]
            data = {"format": "razer-manager-profil", "version": 1, "name": name, "model": m.model.name,
                    "pid": m.model.pid, "dpi_active": st.active, "dpi_stages": st.stages, "buttons": buttons,
                    "scroll": m.get_scroll(p) if m.model.scroll_features else None, "pc_actions": pcs,
                    "stage_colors": self.cfg["stage_colors"], "light_mode": self.cfg["light_mode"],
                    "hardware_light": self.cfg["hardware_light"], "software_light": self.cfg["software_light"]}
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
            return
        safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in name).strip() or "profil"
        path, _ = QFileDialog.getSaveFileName(self, "Profil speichern",
                                              os.path.join(os.path.expanduser("~"), f"{safe}.razerprofil.json"),
                                              "Razer-Manager-Profil (*.json)")
        if path:
            with open(path, "w") as f:
                json.dump(data, f, indent=1, ensure_ascii=False)
            self.statusBar().showMessage(f"Profil gespeichert: {path}", 6000)

    @staticmethod
    def _is_risky(action: dict | None) -> bool:
        return bool(action) and action.get("type") in ("launch", "macro")

    def _review_imported_actions(self, data: dict, pc_in: dict) -> dict | None:
        """Zeigt Befehle/Makros eines fremden Profils an. Rückgabe: erlaubte Aktionen oder None (Abbruch)."""
        names = {b.id: b.name for b in self.mouse.model.buttons}
        used_by: dict[str, list[str]] = {}
        for bid_s, hexa in data.get("buttons", {}).items():
            sk = self._slot_of(Action.decode(bytes.fromhex(hexa)))
            if sk:
                used_by.setdefault(sk, []).append(names.get(int(bid_s, 16), bid_s))
        lines = []
        for sk, act in pc_in.items():
            for label, part in (("kurz", act), ("lang", act.get("hold"))):
                if not self._is_risky(part):
                    continue
                who = ", ".join(used_by.get(sk, ["?"]))
                if part["type"] == "launch":
                    lines.append(f"• {who} ({label}): BEFEHL  {part.get('command', '')}")
                else:
                    macro = part.get("macro", "").strip().replace("\n", " ⏎ ")
                    lines.append(f"• {who} ({label}): MAKRO  {macro[:300]}")
        if not lines:
            return dict(pc_in)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Befehle und Makros im Profil")
        box.setText("Dieses Profil enthält Befehle bzw. Makros. Ein Befehl wird beim Tastendruck ausgeführt, "
                    "ein Makro tippt Text – beides kann bei fremden Dateien Schaden anrichten.\n\n"
                    "Übernimm sie nur, wenn du jede Zeile verstehst und der Quelle vertraust:")
        box.setInformativeText("\n".join(lines))
        safe_btn = box.addButton("Ohne Befehle und Makros (sicher)", QMessageBox.ButtonRole.AcceptRole)
        all_btn = box.addButton("Alles übernehmen", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(safe_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is all_btn:
            return dict(pc_in)
        if clicked is not safe_btn:
            return None
        safe = {}
        for sk, act in pc_in.items():
            if self._is_risky(act):
                continue
            act = dict(act)
            if self._is_risky(act.get("hold")):
                act.pop("hold", None)
            safe[sk] = act
        return safe

    def _import_profile(self):
        path, _ = QFileDialog.getOpenFileName(self, "Profil importieren", os.path.expanduser("~"),
                                              "Razer-Manager-Profil (*.json)")
        if not path:
            return
        try:
            with open(path) as f:
                data = json.load(f)
            if data.get("format") != "razer-manager-profil":
                raise ValueError("Das ist keine Profil-Datei des Razer Managers.")
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
            return
        m, p = self.mouse, self.edit_profile
        if data.get("pid") != m.model.pid and QMessageBox.question(
                self, "Anderes Modell", f"Das Profil stammt von „{data.get('model')}“. Trotzdem laden?"
        ) != QMessageBox.StandardButton.Yes:
            return
        if QMessageBox.question(self, "Profil importieren",
                                f"„{data.get('name', '?')}“ in Profil {p} laden? Die bisherigen Einstellungen "
                                f"von Profil {p} werden überschrieben.") != QMessageBox.StandardButton.Yes:
            return
        # Sicherheit: Befehle und Makros aus fremden Dateien nie ungefragt übernehmen
        pc_in = data.get("pc_actions", {}) or {}
        safe_pc = self._review_imported_actions(data, pc_in)
        if safe_pc is None:
            return
        with_light = QMessageBox.question(self, "Beleuchtung", "Auch Beleuchtung und DPI-Farben übernehmen?") \
            == QMessageBox.StandardButton.Yes
        try:
            targets = self._targets()
            self.mouse.set_stages(p, DpiStages(int(data["dpi_active"]), [tuple(x) for x in data["dpi_stages"]]))
            if 0 in targets:
                self.mouse.set_stages(0, DpiStages(int(data["dpi_active"]), [tuple(x) for x in data["dpi_stages"]]))
            # PC-Aktionen bekommen freie Tastenkombinationen (ohne die des überschriebenen Profils)
            used = {sk for sk, who in self._slot_users().items()
                    if any(prof not in (p, 0) for prof, _bid in who)}
            free = [actions.slot_key(mo, k) for mo, k in actions.SLOTS if actions.slot_key(mo, k) not in used]
            remap = {}
            known = {b.id for b in m.model.buttons}
            for bid_s, hexa in data.get("buttons", {}).items():
                bid = int(bid_s, 16)
                if bid not in known:
                    continue
                a = Action.decode(bytes.fromhex(hexa))
                sk = self._slot_of(a)
                if sk and sk in pc_in and sk not in safe_pc:
                    # Aktion wurde beim Prüfen abgelehnt -> Taste auf Werkseinstellung
                    a = Action.decode(next(b.factory for b in m.model.buttons if b.id == bid))
                    sk = None
                if sk and sk in safe_pc:
                    if sk not in remap:
                        if not free:
                            raise RazerError("Keine freien Tastenkombinationen für PC-Aktionen mehr.")
                        remap[sk] = free.pop(0)
                        self.cfg["pc_actions"][remap[sk]] = safe_pc[sk]
                    mo, k = (int(x, 16) for x in remap[sk].split(":"))
                    a = Action.key(mo, k)
                for t in targets:
                    self.mouse.set_button(t, bid, a)
            if data.get("scroll") and m.model.scroll_features:
                for t in targets:
                    self.mouse.set_scroll(t, **data["scroll"])
            if with_light:
                for key in ("stage_colors", "light_mode", "hardware_light", "software_light"):
                    if key in data:
                        self.cfg[key] = data[key]
                self.light.cfg = self.cfg
                if self.cfg["light_mode"] == "hardware":
                    self.light.restore_hardware(store=True)
                self.light.refresh()
                self._load_light()
            settings.save(self.cfg)
            self.statusBar().showMessage(f"„{data.get('name')}“ in Profil {p} geladen.", 6000)
        except (RazerError, OSError, KeyError, ValueError) as e:
            QMessageBox.warning(self, "Fehler", f"Import abgebrochen: {e}")
        self.load_profile()

    def _auto_backup(self):
        d = os.path.join(CONFIG_DIR, "backups")
        serial = self.mouse.serial() or "unbekannt"
        path = os.path.join(d, f"original-{serial}.json")
        if not os.path.exists(path):
            settings.secure_write(path, json.dumps(self.mouse.snapshot(), indent=1))

    def _save_backup(self):
        default = os.path.join(os.path.expanduser("~"), f"razer-{datetime.date.today()}.json")
        path, _ = QFileDialog.getSaveFileName(self, "Sicherung speichern", default, "JSON (*.json)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with open(path, "w") as f:
                json.dump(self.mouse.snapshot(), f, indent=1)
            self.statusBar().showMessage(f"Gespeichert: {path}", 5000)
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
        finally:
            QApplication.restoreOverrideCursor()

    def _load_backup(self):
        path, _ = QFileDialog.getOpenFileName(self, "Sicherung wiederherstellen", CONFIG_DIR, "JSON (*.json)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with open(path) as f:
                data = json.load(f)
            if data.get("pid") != self.mouse.model.pid:
                raise RazerError("Die Sicherung stammt von einem anderen Mausmodell.")
            self.mouse.restore(data)
            self.statusBar().showMessage("Sicherung wiederhergestellt.", 5000)
        except (RazerError, OSError, ValueError, KeyError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self.load_profile()

    def closeEvent(self, e):
        if not self._quitting and self.cfg["close_to_tray"] and self.tray.isVisible():
            e.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage("Razer Manager läuft im Hintergrund weiter",
                                      "Öffnen oder Beenden über das Maus-Symbol in der Taskleiste.",
                                      QIcon.fromTheme("input-mouse"), 4000)
            return
        # Wirklich beenden: Software-Bilder stoppen, Hardware-Effekt und eingestelltes Profil zurück
        self.light.shutdown()
        if self.mouse and self.live_profile and self.live_profile != self.active:
            try:
                self.mouse.apply_profile_live(self.active)
            except (RazerError, OSError):
                pass
        self._stop_reader()
        self._stop_keywatch()
        if self.notifywatch:
            self.notifywatch.stop()
        self._save_stats()
        self.appwatch.stop()
        if self.events:
            self.events.stop()
        self.tray.hide()
        super().closeEvent(e)
        QApplication.quit()


def _excepthook(exc_type, exc, tb):
    """Unerwartete Fehler anzeigen statt das Programm abstürzen zu lassen (PyQt6 bricht sonst ab)."""
    import traceback
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    sys.stderr.write(text)
    if QApplication.instance():
        box = QMessageBox(QMessageBox.Icon.Critical, "Unerwarteter Fehler",
                          f"{exc_type.__name__}: {exc}\n\nDas Programm läuft weiter.")
        box.setDetailedText(text)
        box.exec()


def main():
    sys.excepthook = _excepthook
    tray_only = "--tray" in sys.argv
    app = QApplication(sys.argv)
    app.setApplicationName("Razer Manager")
    app.setDesktopFileName("razer-manager")
    app.setQuitOnLastWindowClosed(False)

    # Nur eine Instanz: läuft schon eine, wird deren Fenster gezeigt
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_NAME)
    if sock.waitForConnected(300):
        if not tray_only:
            sock.write(b"show")
            sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return
    QLocalServer.removeServer(INSTANCE_NAME)
    server = QLocalServer()
    server.listen(INSTANCE_NAME)

    win = MainWindow()

    def on_connection():
        conn = server.nextPendingConnection()
        if conn and (conn.waitForReadyRead(300) or conn.bytesAvailable()):
            if bytes(conn.readAll()).startswith(b"show"):
                win.show_window()

    server.newConnection.connect(on_connection)
    if not tray_only or not QSystemTrayIcon.isSystemTrayAvailable():
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
