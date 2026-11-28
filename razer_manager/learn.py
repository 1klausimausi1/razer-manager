# SPDX-License-Identifier: GPL-3.0-or-later
"""Lernmodus: Gerätebeschreibung für eine (noch) unbekannte Razer-Maus erstellen.

Ablauf: Gerät wählen → Tasten automatisch finden und per Drücken benennen →
Licht-Zonen und einzelne LEDs zuordnen → als JSON speichern (und auf GitHub teilen).
"""
from __future__ import annotations

import json
import os

from PyQt6.QtCore import Qt, pyqtSignal
from .i18n_qt import (
    QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import actions
from .device import (
    MODELS, USER_MODEL_DIR, Action, ButtonInfo, Model, RazerError, RazerMouse, find_devices, model_to_dict,
)

KNOWN_BUTTONS = {
    0x01: "Linke Maustaste", 0x02: "Rechte Maustaste", 0x03: "Mausrad-Klick", 0x04: "Seitentaste hinten",
    0x05: "Seitentaste vorne", 0x09: "Mausrad hoch", 0x0A: "Mausrad runter", 0x0E: "Scrollmodus-Taste",
    0x0F: "Sniper-Taste", 0x34: "Mausrad nach links kippen", 0x35: "Mausrad nach rechts kippen",
    0x60: "DPI-Taste", 0x6A: "Profiltaste",
}
KNOWN_ZONES = {0x00: "Gesamt", 0x01: "Mausrad", 0x04: "Logo", 0x05: "Beleuchtung", 0x0A: "Unterbodenleiste",
               0x10: "Seitenleiste links", 0x11: "Seitenleiste rechts"}
PROTECTED = {0x01, 0x02}   # Links-/Rechtsklick bleiben beim Benennen unangetastet


def detect_transaction_id(found) -> int:
    for tid in (0x1F, 0x3F, 0xFF, 0x9F):
        mouse = None
        try:
            mouse = RazerMouse(found)
            mouse.model = Model(found.pid, found.name, tid, 20000, 5, 1, [], {}, [1000, 500, 125], False)
            mouse.command(0x00, 0x81, 0x02)
            return tid
        except (RazerError, OSError):
            continue
        finally:
            if mouse:
                mouse.close()
    raise RazerError("Die Maus antwortet auf keine bekannte Transaction-ID.")


def scan_buttons(mouse: RazerMouse, profile: int = 1) -> list[tuple[int, bytes]]:
    found = []
    for bid in range(1, 0x80):
        try:
            r = mouse.command(0x02, 0x8C, 0x0A, [profile, bid, 0])
        except RazerError:
            continue
        if r[1] == bid:
            found.append((bid, bytes(r[3:3 + 2 + r[4]])))
    return found


def scan_zones(mouse: RazerMouse) -> list[int]:
    zones = []
    for z in range(0, 0x20):
        try:
            mouse.command(0x0F, 0x84, 0x03, [0x01, z])
            zones.append(z)
        except RazerError:
            continue
    return [z for z in zones if z != 0x00] or zones


class LearnWizard(QDialog):
    slotSeen = pyqtSignal(str)

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Lernmodus – neue Razer-Maus anlernen")
        self.resize(720, 560)
        self.mouse: RazerMouse | None = None
        self.own_mouse = False
        self.found = None
        self.model: Model | None = None
        self.mapping: dict[str, int] = {}     # Slot -> Tasten-ID während des Benennens
        self.saved_live: dict[int, Action] = {}
        self.watch = None
        self.slotSeen.connect(self._slot_seen)

        lay = QVBoxLayout(self)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        nav = QHBoxLayout()
        self.back = QPushButton("◀ Zurück"); self.next = QPushButton("Weiter ▶"); cancel = QPushButton("Abbrechen")
        nav.addWidget(cancel); nav.addStretch(); nav.addWidget(self.back); nav.addWidget(self.next)
        lay.addLayout(nav)
        cancel.clicked.connect(self.reject)
        self.back.clicked.connect(lambda: self._go(self.stack.currentIndex() - 1))
        self.next.clicked.connect(self._next)
        self._page_device(); self._page_buttons(); self._page_leds(); self._page_save()
        self._go(0)

    # --- Seiten -------------------------------------------------------------------
    def _page_device(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addWidget(QLabel("<h3>1. Gerät wählen</h3>Der Lernmodus erstellt eine Gerätebeschreibung für eine Razer-Maus, "
                           "die der Razer Manager noch nicht kennt. Die Maus muss angeschlossen sein."))
        self.dev_combo = QComboBox()
        for d in find_devices():
            known = " (bereits bekannt)" if d.pid in MODELS else ""
            self.dev_combo.addItem(f"{d.name}  [1532:{d.pid:04x}]{known}", d)
        v.addWidget(self.dev_combo)
        self.dev_info = QLabel(""); self.dev_info.setWordWrap(True)
        v.addWidget(self.dev_info)
        v.addStretch()
        self.stack.addWidget(w)

    def _page_buttons(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addWidget(QLabel("<h3>2. Tasten</h3>Gefundene Tasten. Namen kannst du direkt in der Tabelle ändern. "
                           "Mit „Tasten durch Drücken benennen“ drückst du einfach eine Taste an der Maus, "
                           "dann wird die passende Zeile markiert (Links-/Rechtsklick bleiben dabei normal)."))
        self.btn_table = QTableWidget(0, 3)
        self.btn_table.setHorizontalHeaderLabels(["ID", "Name", "Werkseinstellung"])
        self.btn_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.btn_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.btn_table, 1)
        self.press_btn = QPushButton("Tasten durch Drücken benennen")
        self.press_btn.setCheckable(True)
        self.press_btn.toggled.connect(self._press_mode)
        v.addWidget(self.press_btn)
        self.press_info = QLabel(""); self.press_info.setStyleSheet("color: gray")
        v.addWidget(self.press_info)
        self.stack.addWidget(w)

    def _page_leds(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addWidget(QLabel("<h3>3. Beleuchtung</h3>Gefundene Licht-Zonen (Namen änderbar). Für Software-Effekte "
                           "werden die einzeln steuerbaren LEDs gebraucht: Anzahl eingeben, dann jede LED "
                           "aufleuchten lassen und ihrer Zone zuordnen. Ohne LEDs (0) gibt es nur Hardware-Effekte."))
        self.zone_table = QTableWidget(0, 2)
        self.zone_table.setHorizontalHeaderLabels(["Zone", "Name"])
        self.zone_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.zone_table.setMaximumHeight(140)
        v.addWidget(self.zone_table)
        f = QFormLayout()
        self.led_count = QSpinBox(); self.led_count.setRange(0, 64)
        self.led_count.valueChanged.connect(self._led_count_changed)
        f.addRow("Anzahl einzelner LEDs:", self.led_count)
        row = QHBoxLayout()
        self.led_idx = QSpinBox(); self.led_idx.setRange(0, 0)
        self.led_idx.valueChanged.connect(self._show_led)
        self.led_zone = QComboBox()
        self.led_zone.currentIndexChanged.connect(self._assign_led)
        row.addWidget(QLabel("LED")); row.addWidget(self.led_idx); row.addWidget(QLabel("leuchtet – gehört zu:"))
        row.addWidget(self.led_zone, 1)
        f.addRow(row)
        v.addLayout(f)
        self.led_summary = QLabel(""); self.led_summary.setWordWrap(True); self.led_summary.setStyleSheet("color: gray")
        v.addWidget(self.led_summary)
        v.addStretch()
        self.led_assign: dict[int, int] = {}
        self.stack.addWidget(w)

    def _page_save(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addWidget(QLabel("<h3>4. Speichern und teilen</h3>"))
        f = QFormLayout()
        self.name_edit = QLineEdit()
        self.dpi_max = QSpinBox(); self.dpi_max.setRange(1000, 50000); self.dpi_max.setSingleStep(1000)
        self.dpi_max.setValue(20000)
        f.addRow("Name der Maus:", self.name_edit)
        f.addRow("Höchste DPI (siehe Datenblatt):", self.dpi_max)
        v.addLayout(f)
        self.json_view = QPlainTextEdit(); self.json_view.setReadOnly(True)
        v.addWidget(self.json_view, 1)
        row = QHBoxLayout()
        copy = QPushButton("In Zwischenablage kopieren")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.json_view.toPlainText()))
        row.addWidget(copy); row.addStretch()
        v.addLayout(row)
        hint = QLabel("Nach dem Speichern erkennt der Razer Manager die Maus. Damit andere auch etwas davon haben: "
                      "die Beschreibung im Projekt auf GitHub als Issue einreichen.")
        hint.setWordWrap(True); hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        self.stack.addWidget(w)

    # --- Navigation ---------------------------------------------------------------------
    def _go(self, idx: int):
        idx = max(0, min(self.stack.count() - 1, idx))
        if self.stack.currentIndex() == 1 and idx != 1:
            self.press_btn.setChecked(False)
        if self.stack.currentIndex() == 2 and idx != 2:
            self._end_led_test()
        self.stack.setCurrentIndex(idx)
        self.back.setEnabled(idx > 0)
        self.next.setText("Speichern" if idx == self.stack.count() - 1 else "Weiter ▶")
        if idx == 2:
            self._start_led_test()
        if idx == 3:
            self._update_json()

    def _next(self):
        i = self.stack.currentIndex()
        try:
            if i == 0:
                self._open_device()
            elif i == 3:
                self._save()
                return
        except (RazerError, OSError) as e:
            QMessageBox.warning(self, "Fehler", str(e))
            return
        self._go(i + 1)

    # --- Schritt 1 -----------------------------------------------------------------------
    def _open_device(self):
        found = self.dev_combo.currentData()
        if found is None:
            raise RazerError("Keine Razer-Maus gefunden.")
        self._close_mouse()
        self.found = found
        if self.main.found and self.main.found.control == found.control and self.main.mouse:
            self.mouse, self.own_mouse = self.main.mouse, False
            tid = self.mouse.model.transaction_id
        else:
            tid = detect_transaction_id(found)
            self.mouse, self.own_mouse = RazerMouse(found), True
        try:
            profiles = self.mouse.command(0x05, 0x81, 0x02)[0]
        except RazerError:
            profiles = 1
        profiles = profiles if 1 <= profiles <= 5 else 1
        try:
            self.mouse.command(0x02, 0x94, 0x02, [1])
            scroll = True
        except RazerError:
            scroll = False
        base = self.mouse.model if not self.own_mouse else None
        self.model = Model(found.pid, found.name.replace("Razer Razer", "Razer"), tid,
                           base.dpi_max if base else 20000, 5, profiles, [], {}, [1000, 500, 125], scroll,
                           base.led_count if base else 0, dict(base.led_zones) if base else {})
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            btns = scan_buttons(self.mouse, 1)
            zones = scan_zones(self.mouse)
        finally:
            QApplication.restoreOverrideCursor()
        known = MODELS.get(found.pid)
        names = {b.id: b.name for b in known.buttons} if known else {}
        self.btn_table.setRowCount(len(btns))
        for r, (bid, fac) in enumerate(btns):
            it = QTableWidgetItem(f"{bid:#04x}"); it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it.setData(Qt.ItemDataRole.UserRole, fac.hex())
            self.btn_table.setItem(r, 0, it)
            self.btn_table.setItem(r, 1, QTableWidgetItem(names.get(bid) or KNOWN_BUTTONS.get(bid, f"Taste {bid:#04x}")))
            d = QTableWidgetItem(Action.decode(fac).describe()); d.setFlags(d.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.btn_table.setItem(r, 2, d)
        znames = known.zones if known else {}
        self.zone_table.setRowCount(len(zones))
        self.led_zone.blockSignals(True); self.led_zone.clear(); self.led_zone.addItem("– keine / nicht sichtbar –", None)
        for r, z in enumerate(zones):
            it = QTableWidgetItem(f"{z:#04x}"); it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.zone_table.setItem(r, 0, it)
            name = znames.get(z) or KNOWN_ZONES.get(z, f"Zone {z:#04x}")
            self.zone_table.setItem(r, 1, QTableWidgetItem(name))
            self.led_zone.addItem(name, z)
        self.led_zone.blockSignals(False)
        self.led_assign = {i: z for z, idx in self.model.led_zones.items() for i in idx}
        self.led_count.setValue(self.model.led_count)
        self.name_edit.setText(self.model.name)
        self.dpi_max.setValue(self.model.dpi_max)
        self.dev_info.setText(f"Transaction-ID {tid:#04x} · {profiles} Profil(e) · Scrollrad-Funktionen: "
                              f"{'ja' if scroll else 'nein'} · {len(btns)} Tasten · {len(zones)} Licht-Zonen gefunden")

    # --- Schritt 2: Tasten durch Drücken ---------------------------------------------------
    def _press_mode(self, on: bool):
        if on:
            if not self.found or not self.found.keys:
                QMessageBox.information(self, "Hinweis", "Diese Maus hat kein Tastatur-Interface – bitte von Hand benennen.")
                self.press_btn.setChecked(False)
                return
            self.main.pause_for_learning(True)
            self.mapping, self.saved_live = {}, {}
            slots = iter(actions.slot_key(m, k) for m, k in actions.SLOTS)
            try:
                for r in range(self.btn_table.rowCount()):
                    bid = int(self.btn_table.item(r, 0).text(), 16)
                    if bid in PROTECTED:
                        continue
                    sk = next(slots, None)
                    if not sk:
                        break
                    self.saved_live[bid] = self.mouse.get_button(0, bid)
                    mo, k = (int(x, 16) for x in sk.split(":"))
                    self.mouse.set_button(0, bid, Action.key(mo, k))
                    self.mapping[sk] = bid
            except (RazerError, OSError) as e:
                QMessageBox.warning(self, "Fehler", str(e))
            self.watch = actions.KeyWatcher(self.found.keys, lambda sk, pressed: pressed and self.slotSeen.emit(sk))
            self.watch.start()
            self.press_btn.setText("Fertig mit Benennen")
            self.press_info.setText("Drücke jetzt eine Taste an der Maus …")
        else:
            if self.watch:
                self.watch.stop(); self.watch = None
            for bid, a in self.saved_live.items():
                try:
                    self.mouse.set_button(0, bid, a)
                except (RazerError, OSError):
                    pass
            self.saved_live = {}
            self.main.pause_for_learning(False)
            self.press_btn.setText("Tasten durch Drücken benennen")
            self.press_info.setText("")

    def _slot_seen(self, sk: str):
        bid = self.mapping.get(sk)
        if bid is None:
            return
        for r in range(self.btn_table.rowCount()):
            if int(self.btn_table.item(r, 0).text(), 16) == bid:
                self.btn_table.setCurrentCell(r, 1)
                self.btn_table.editItem(self.btn_table.item(r, 1))
                self.press_info.setText(f"Erkannt: Taste {bid:#04x} – Namen eintippen, Enter, nächste Taste drücken.")

    # --- Schritt 3: LEDs ---------------------------------------------------------------------
    def _start_led_test(self):
        self.main.light.set_override({"effect": "__program__"})   # Razer Manager lässt die LEDs in Ruhe
        self._led_count_changed(self.led_count.value())

    def _end_led_test(self):
        self.main.light.set_override(None)
        self.main.light.custom_active = True
        self.main.light.refresh()
        if self.main.cfg["auto_profiles"]["enabled"]:
            self.main._apply_auto()

    def _led_count_changed(self, n: int):
        self.led_idx.setRange(0, max(0, n - 1))
        self.led_idx.setEnabled(n > 0); self.led_zone.setEnabled(n > 0)
        self.led_assign = {i: z for i, z in self.led_assign.items() if i < n}
        self._show_led()

    def _show_led(self, *_):
        n = self.led_count.value()
        if n and self.mouse and self.stack.currentIndex() == 2:
            i = self.led_idx.value()
            self.mouse.model, saved = Model(**{**self.model.__dict__, "led_count": n}), self.mouse.model
            try:
                self.mouse.set_custom_frame([(255, 255, 255) if j == i else (0, 0, 0) for j in range(n)])
                self.mouse.enable_custom_frame()
            except (RazerError, OSError):
                pass
            finally:
                self.mouse.model = saved
            self.led_zone.blockSignals(True)
            self.led_zone.setCurrentIndex(max(0, self.led_zone.findData(self.led_assign.get(i))))
            self.led_zone.blockSignals(False)
        self._led_summary()

    def _assign_led(self, *_):
        z = self.led_zone.currentData()
        i = self.led_idx.value()
        if z is None:
            self.led_assign.pop(i, None)
        else:
            self.led_assign[i] = z
        self._led_summary()
        if i < self.led_count.value() - 1:
            self.led_idx.setValue(i + 1)       # gleich zur nächsten LED

    def _led_summary(self):
        names = {self.led_zone.itemData(k): self.led_zone.itemText(k) for k in range(1, self.led_zone.count())}
        groups: dict[int, list[int]] = {}
        for i, z in sorted(self.led_assign.items()):
            groups.setdefault(z, []).append(i)
        self.led_summary.setText("Zuordnung: " + ("; ".join(f"{names.get(z, z)}: {idx}" for z, idx in groups.items())
                                                  or "noch keine"))

    # --- Schritt 4 ------------------------------------------------------------------------------
    def _collect(self) -> Model:
        m = self.model
        buttons = [ButtonInfo(int(self.btn_table.item(r, 0).text(), 16), self.btn_table.item(r, 1).text().strip()
                              or self.btn_table.item(r, 0).text(),
                              bytes.fromhex(self.btn_table.item(r, 0).data(Qt.ItemDataRole.UserRole)))
                   for r in range(self.btn_table.rowCount())]
        zones = {int(self.zone_table.item(r, 0).text(), 16): self.zone_table.item(r, 1).text().strip()
                 for r in range(self.zone_table.rowCount())}
        led_zones: dict[int, list[int]] = {}
        for i, z in sorted(self.led_assign.items()):
            led_zones.setdefault(z, []).append(i)
        return Model(m.pid, self.name_edit.text().strip() or m.name, m.transaction_id, self.dpi_max.value(),
                     m.max_stages, m.profiles, buttons, zones, m.polling_rates, m.scroll_features,
                     self.led_count.value() if led_zones else 0, led_zones)

    def _update_json(self):
        if self.model:
            self.json_view.setPlainText(json.dumps(model_to_dict(self._collect()), indent=1, ensure_ascii=False))

    def _save(self):
        if not self.model:
            return
        m = self._collect()
        from .settings import secure_write
        path = os.path.join(USER_MODEL_DIR, f"1532-{m.pid:04x}.json")
        secure_write(path, json.dumps(model_to_dict(m), indent=1, ensure_ascii=False))
        MODELS[m.pid] = m
        QMessageBox.information(self, "Gespeichert", f"Gerätebeschreibung gespeichert:\n{path}\n\n"
                                "Der Razer Manager verbindet sich jetzt neu mit der Maus.")
        self.accept()
        self.main.connect_device()

    # --- Aufräumen --------------------------------------------------------------------------------
    def _close_mouse(self):
        if self.mouse and self.own_mouse:
            self.mouse.close()
        self.mouse = None

    def done(self, r):
        self.press_btn.setChecked(False)
        if self.stack.currentIndex() == 2:
            self._end_led_test()
        self._close_mouse()
        super().done(r)
