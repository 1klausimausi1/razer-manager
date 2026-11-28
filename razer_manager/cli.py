# SPDX-License-Identifier: GPL-3.0-or-later
"""Kommandozeile: razer-manager-cli <befehl> …"""
import argparse
import json
import sys

from . import keymap
from .i18n import tr
from .device import Action, DpiStages, RazerError, RazerMouse, find_devices


def open_mouse() -> RazerMouse:
    devs = find_devices()
    if not devs:
        sys.exit(tr("Keine Razer-Maus gefunden."))
    return RazerMouse(devs[0])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="razer-manager-cli", description=tr("Razer-Maus ohne Kernelmodul einstellen"))
    ap.add_argument("-p", "--profile", type=int, help=tr("Onboard-Profil 1–5 (Standard: aktives Profil)"))
    from . import __version__
    ap.add_argument("--version", action="version", version=f"razer-manager {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help=tr("Geräteinfos, DPI-Stufen, Tastenbelegung anzeigen"))
    s = sub.add_parser("dpi", help=tr("aktuelle DPI setzen (bis zum nächsten Stufenwechsel)"))
    s.add_argument("value", type=int)
    s = sub.add_parser("stages", help=tr("DPI-Stufen setzen, z. B. 400,800,1600"))
    s.add_argument("values")
    s.add_argument("--active", type=int, default=1, help=tr("aktive Stufe (1-basiert)"))
    s = sub.add_parser("poll", help=tr("Abfragerate setzen"))
    s.add_argument("hz", type=int, choices=[125, 500, 1000])
    s = sub.add_parser("backup", help=tr("alle Profile in eine Datei sichern"))
    s.add_argument("file")
    s = sub.add_parser("restore", help=tr("Sicherung zurückspielen"))
    s.add_argument("file")
    sub.add_parser("factory-buttons", help=tr("alle Tasten des Profils auf Werkseinstellung"))
    a = ap.parse_args(argv)

    m = open_mouse()
    active = m.active_profile()
    prof = a.profile or active
    targets = [prof, 0] if prof == active else [prof]
    try:
        if a.cmd == "info":
            print(tr(f"{m.model.name}  Firmware {m.firmware()}  Seriennr. {m.serial()}"))
            print(tr(f"Aktives Profil: {active}   Aktuelle DPI: {m.get_dpi()[0]}   Abfragerate: {m.get_polling_rate()} Hz"))
            st = m.get_stages(prof)
            print(tr(f"\nProfil {prof} – DPI-Stufen:"))
            for i, (x, y) in enumerate(st.stages, 1):
                print(tr(f"  {'*' if i == st.active else ' '} Stufe {i}: {x}") + (f" / {y}" if x != y else ""))
            print(tr("\nTasten:"))
            for b in m.model.buttons:
                print(f"  {tr(b.name):28} {tr(m.get_button(prof, b.id).describe(keyname=keymap.combo_label))}")
        elif a.cmd == "dpi":
            m.set_dpi(a.value)
        elif a.cmd == "stages":
            vals = [int(v) for v in a.values.split(",")]
            m.set_stages(prof, DpiStages(a.active, [(v, v) for v in vals]))
            if prof == active:
                m.set_dpi(vals[min(a.active, len(vals)) - 1])
        elif a.cmd == "poll":
            m.set_polling_rate(a.hz)
        elif a.cmd == "backup":
            with open(a.file, "w") as f:
                json.dump(m.snapshot(), f, indent=1)
        elif a.cmd == "restore":
            with open(a.file) as f:
                m.restore(json.load(f))
        elif a.cmd == "factory-buttons":
            for b in m.model.buttons:
                for t in targets:
                    m.set_button(t, b.id, Action.decode(b.factory))
        print("OK")
    except RazerError as e:
        sys.exit(tr(f"Fehler: {e}"))


if __name__ == "__main__":
    main()
