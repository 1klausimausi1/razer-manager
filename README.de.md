# Razer Manager

**Razer-Mäuse unter Linux einstellen, ohne Kernelmodul.** Funktioniert daher auch mit aktivem
**Secure Boot**, wo das Kernelmodul von OpenRazer nicht geladen wird.

[🇬🇧 English version](README.md)

Getestet mit der **Razer Basilisk V3** (USB-ID `1532:0099`) unter Fedora / KDE Plasma (Wayland).
Andere Razer-Mäuse lassen sich mit dem eingebauten **Lernmodus** ergänzen.

> 🤖 **Mit KI-Unterstützung entwickelt:** Der Großteil des Codes wurde von einem KI-Assistenten
> (Claude von Anthropic) geschrieben. Mehr dazu unter [KI-Unterstützung](#ki-unterstützung).

![Tasten](docs/de/tasten.png)

## Funktionen

| Bereich | Was geht |
|---|---|
| **Empfindlichkeit** | 1–5 DPI-Stufen (100–26000 DPI, X/Y getrennt möglich), Abfragerate 125/500/1000 Hz, Live-Anzeige |
| **Tasten** | alle 13 Tasten direkt in der Maus umbelegen: Maustasten (auch Turbo), Tastatur-Tasten und Kombinationen (Aufnahme per Tastendruck), Medientasten, DPI hoch/runter/durchschalten, Sniper mit eigener DPI, Scrollmodus, Profilwechsel, deaktivieren |
| **PC-Aktionen & Makros** | Taste startet ein Programm oder einen Befehl, macht einen Screenshot, sperrt den Bildschirm, löst KDE-Fensteraktionen aus (Übersicht, Arbeitsfläche wechseln …) oder tippt Makros (Text, Tastenkombinationen, Pausen). **Kurz drücken / lang halten** = zwei Aktionen pro Taste |
| **Scrollrad** | Freilauf, Scroll-Beschleunigung, Smart-Reel |
| **Beleuchtung** | Mausrad, Logo, Unterbodenleiste. *Hardware-Effekte* (in der Maus gespeichert): Aus, Statisch, Spektrum, Welle (mit Tempo). *Software-Effekte*: Atmen, Atmen (2 Farben), Reaktiv, Regenbogen-Welle, Sternenhimmel, Lauflicht, **Musik-Visualizer**, **Ambilight** (Maus leuchtet in den Bildschirmfarben) |
| **DPI-Farben** | jede DPI-Stufe in eigener Farbe (Leiste blitzt auf / Mausrad zeigt die Stufe), Sniper-Taste färbt die Maus |
| **Benachrichtigungen** | Maus blinkt bei neuen Desktop-Benachrichtigungen, optional nur für bestimmte Programme |
| **Onboard-Profile** | festlegen, welche der 5 Profile die Profiltaste durchschaltet; Wechsel werden erkannt und eingeblendet |
| **Automatik** | Profil und Licht pro Programm – z. B. bekommt ein Spiel eigene DPI, Tasten und Farbe (KDE Plasma) |
| **Maus-Wiggler** | hält den PC wach: unsichtbar, Kreis, Zickzack oder **eigene aufgenommene Bewegung**, alle X Sekunden, Auto-Aus, Tray-Menü; bricht ab, sobald die echte Maus bewegt wird |
| **Statistik & Diagnose** | Klicks, Mausrad, Strecke; Warnung bei prellenden Schaltern (ungewollte Doppelklicks); Abfrageraten- und Sensor-Test |
| **Sonstiges** | Tray-Symbol, Autostart, Einblendung (KDE-OSD), Licht aus bei Sperre, Sicherung/Wiederherstellung, Export/Import einzelner Profile, Lernmodus für andere Mäuse, Kommandozeile, **deutsche und englische Oberfläche**, deutsches und US-Tastaturlayout |

Tasten, DPI-Stufen und Hardware-Effekte werden **in der Maus gespeichert** und funktionieren auch ohne dieses
Programm (auch unter Windows). Software-Effekte, PC-Aktionen, Makros, Automatik, Wiggler und Einblendungen
brauchen das laufende Programm (Tray/Autostart).

| | |
|---|---|
| ![DPI](docs/de/dpi.png) | ![Beleuchtung](docs/de/beleuchtung.png) |
| ![Automatik](docs/de/automatik.png) | ![Wiggler](docs/de/wiggler.png) |

## Installation

Voraussetzungen: Python ≥ 3.10 und PyQt6 (`sudo dnf install python3-pyqt6` bzw. `sudo apt install python3-pyqt6`).
Optional: `numpy` + PipeWire (`pw-record`) für den Musik-Visualizer, GStreamer mit `pipewiresrc` und PyGObject
für Ambilight. Die Fenster-Erkennung (Automatik) braucht KDE Plasma.

```bash
git clone https://github.com/1klausimausi1/razer-manager.git
cd razer-manager
./install.sh
```

Das Skript installiert nach `~/.local/share/razer-manager`, legt einen Startmenü-Eintrag sowie die Befehle
`razer-manager` und `razer-manager-cli` an und richtet einmalig (mit `sudo`) die udev-Regel
`/etc/udev/rules.d/70-razer-manager.rules` ein, damit der angemeldete Benutzer auf Razer-Mäuse zugreifen darf.
Deinstallieren: `./install.sh --remove`

Alternativ mit pipx (die udev-Regel dann selbst installieren):

```bash
pipx install .
sudo install -m 644 70-razer-manager.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules
```

## Kommandozeile

```bash
razer-manager-cli info                         # Übersicht
razer-manager-cli stages 400,800,1600 --active 2
razer-manager-cli dpi 1200
razer-manager-cli poll 1000
razer-manager-cli backup ~/maus.json
razer-manager-cli restore ~/maus.json
razer-manager-cli -p 2 factory-buttons         # Profil 2: alle Tasten auf Werkseinstellung
```

## Wie es funktioniert

Razer-Mäuse nehmen Befehle als 90-Byte-HID-Feature-Reports entgegen, bei der Basilisk V3 über das
Vendor-Interface 3. Der Razer Manager spricht es direkt über `/dev/hidraw` an, ganz ohne Kernelmodul.

- Tastenbelegung: Befehlsklasse `0x02`, `0x0C` setzen / `0x8C` lesen, Argumente
  `[Profil, Taste, Ebene, Typ, Länge, Parameter…]`. Profil `0` ist der Live-Speicher, `1–5` die Onboard-Profile.
- DPI-Stufen `0x04/0x06`, Effekte `0x0F/0x02`, Einzel-LEDs `0x0F/0x03` (Software-Effekte).
  LEDs der Basilisk V3: 0 = Logo, 1 = Mausrad, 2–12 = Unterbodenleiste (beginnt links vorne).
- Onboard-Profile: `0x05/0x81` liefert die aktivierten Profile, `0x05/0x02 [n]` aktiviert, `0x05/0x03 [n]`
  deaktiviert ein Profil. Ein Profilwechsel per Taste kommt als DPI-Meldung direkt gefolgt von einer Scrollrad-Meldung.
- PC-Aktionen: Die Taste bekommt in der Firmware eine freie Tastenkombination (F14–F19, auch mit Shift/Strg/Alt);
  das Programm erkennt sie über das Tastatur-Interface der Maus. F13 und F20–F23 sind unter KDE belegt.
- Makros und Wiggler nutzen eine virtuelle Tastatur bzw. Maus (`/dev/uinput`).
- Ambilight nutzt das ScreenCast-Portal (KDE fragt um Erlaubnis) und GStreamer/PipeWire, verkleinert auf 32×18 Pixel.
- Eine Sperre (`flock`) verhindert, dass mehrere Programme gleichzeitig mit der Maus reden (sie hat nur einen Antwortspeicher).

## Bekannte Grenzen

- Getestet nur mit der Basilisk V3. Andere Modelle mit dem **Lernmodus** (Reiter Einstellungen) anlernen; die
  Beschreibung landet in `~/.config/razer-manager/models/` – bitte als Issue einreichen.
- Atmen/Reaktiv kann die Basilisk V3 nicht als Hardware-Effekt, deshalb gibt es sie als Software-Effekte.
- Ein Befehl zum direkten Umschalten des aktiven Onboard-Profils wurde nicht gefunden; die Automatik kopiert
  das gewünschte Profil deshalb in den Live-Speicher (gespeicherte Profile bleiben unverändert).
- Hypershift (zweite Tastenebene): Die Ebene ist beschreibbar, der Code für die auslösende Taste ist unbekannt.
  Als Ersatz gibt es „kurz drücken / lang halten“.
- Automatik und Fenster-Erkennung nutzen ein KWin-Skript und funktionieren daher nur unter **KDE Plasma**.
- Spiele mit Razer-Chroma-Effekten steuern die Maus unter Linux nicht (der nötige Razer-Dienst fehlt).

## Sicherheit & Datenschutz

- Läuft komplett als normaler Benutzer; `sudo` nur einmal für die udev-Regel (`uaccess` = nur der angemeldete Benutzer).
- Kein Netzwerkzugriff. Einstellungen, Statistik und Sicherungen liegen in `~/.config/razer-manager/` mit Rechten `0600`.
- Befehle und Makros in importierten Profilen werden angezeigt und müssen bestätigt werden (Standard: ohne sie importieren).
- Benachrichtigungen: Es werden nur Programmname und Überschrift gelesen, nichts gespeichert. Ambilight sieht nur ein
  32×18-Pixel-Bild, nichts wird gespeichert. Der Wiggler schaut nur auf die Razer-Maus, die Tastatur wird nie gelesen.
- Solange der Wiggler läuft, sperrt sich der PC nicht selbst – er hat ein Auto-Aus und pausiert bei gesperrtem Bildschirm.
- Beim ersten Start wird der Originalzustand der Maus gesichert (`~/.config/razer-manager/backups/`).

## Mitmachen

Fehlermeldungen, Übersetzungen und Gerätebeschreibungen für andere Razer-Mäuse (Lernmodus → JSON) sind willkommen.

## KI-Unterstützung

Dieses Projekt ist KI-gestützt entstanden: **Der Großteil des Codes wurde von Claude (Anthropic) geschrieben**,
einschließlich der Entschlüsselung des Maus-Protokolls durch Versuche am Gerät. Der Maintainer hat die
Entwicklung gesteuert, die Funktionen festgelegt und sie an einer echten Razer Basilisk V3 getestet.

Was das für dich bedeutet:
- Getestet wurde mit einem Mausmodell (Basilisk V3) unter Fedora / KDE Plasma – andere Umgebungen sind ungetestet.
- Das Geräteprotokoll ist undokumentiert und wurde durch Ausprobieren ermittelt; das Programm sichert beim
  ersten Start den Originalzustand der Maus (`~/.config/razer-manager/backups/`).
- Reviews, Fehlermeldungen und Verbesserungen sind sehr willkommen – besonders von Leuten, die das Razer-Protokoll kennen.

## Lizenz

GPL-3.0-or-later, siehe [LICENSE](LICENSE).

Dieses Projekt steht in keiner Verbindung zu Razer Inc. „Razer“ und „Basilisk“ sind Marken von Razer Inc.
