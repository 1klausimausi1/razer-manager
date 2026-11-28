# SPDX-License-Identifier: GPL-3.0-or-later
"""Userspace-Treiber für Razer-Mäuse über /dev/hidraw.

Kein Kernelmodul nötig (funktioniert mit Secure Boot): Die Befehle laufen als
90-Byte-HID-Feature-Reports über das Vendor-Interface der Maus.
"""
from __future__ import annotations

import fcntl
import glob
import json
import os
import threading
import time
from dataclasses import dataclass, field

RAZER_VID = 0x1532

# ---------------------------------------------------------------------------
# hidraw ioctl
# ---------------------------------------------------------------------------

def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("H") << 8) | nr


def HIDIOCSFEATURE(size: int) -> int:
    return _ioc(3, 0x06, size)


def HIDIOCGFEATURE(size: int) -> int:
    return _ioc(3, 0x07, size)


STATUS_NEW, STATUS_BUSY, STATUS_OK, STATUS_FAIL, STATUS_TIMEOUT, STATUS_UNSUPPORTED = 0, 1, 2, 3, 4, 5
STATUS_TEXT = {0: "neu", 1: "beschäftigt", 2: "ok", 3: "fehlgeschlagen", 4: "Zeitüberschreitung", 5: "nicht unterstützt"}


class RazerError(Exception):
    pass


# ---------------------------------------------------------------------------
# Gerätebeschreibungen
# ---------------------------------------------------------------------------

@dataclass
class ButtonInfo:
    id: int
    name: str
    factory: bytes  # action_type, len, params…


@dataclass
class Model:
    pid: int
    name: str
    transaction_id: int
    dpi_max: int
    max_stages: int
    profiles: int
    buttons: list[ButtonInfo]
    zones: dict[int, str]
    polling_rates: list[int]
    scroll_features: bool = True
    # Einzeln ansteuerbare LEDs: Zone -> LED-Indizes im Custom-Frame
    led_count: int = 0
    led_zones: dict[int, list[int]] = field(default_factory=dict)


BASILISK_V3 = Model(
    pid=0x0099,
    name="Razer Basilisk V3",
    transaction_id=0x1F,
    dpi_max=26000,
    max_stages=5,
    profiles=5,
    buttons=[
        ButtonInfo(0x01, "Linke Maustaste", bytes.fromhex("010101")),
        ButtonInfo(0x02, "Rechte Maustaste", bytes.fromhex("010102")),
        ButtonInfo(0x03, "Mausrad-Klick", bytes.fromhex("010103")),
        ButtonInfo(0x09, "Mausrad hoch", bytes.fromhex("010109")),
        ButtonInfo(0x0A, "Mausrad runter", bytes.fromhex("01010a")),
        ButtonInfo(0x34, "Mausrad nach links kippen", bytes.fromhex("0e03680014")),
        ButtonInfo(0x35, "Mausrad nach rechts kippen", bytes.fromhex("0e03690014")),
        ButtonInfo(0x05, "Seitentaste vorne", bytes.fromhex("010105")),
        ButtonInfo(0x04, "Seitentaste hinten", bytes.fromhex("010104")),
        ButtonInfo(0x0F, "Sniper-Taste (Daumen)", bytes.fromhex("06050501900190")),
        ButtonInfo(0x60, "DPI-Taste (oben)", bytes.fromhex("060106")),
        ButtonInfo(0x0E, "Scrollmodus-Taste (oben)", bytes.fromhex("070104")),
        ButtonInfo(0x6A, "Profiltaste (Unterseite)", bytes.fromhex("120101")),
    ],
    zones={0x01: "Mausrad", 0x04: "Logo", 0x0A: "Unterbodenleiste"},
    polling_rates=[1000, 500, 125],
    led_count=13,
    # an der Maus ermittelt: 0 = Logo, 1 = Mausrad, 2–12 = Leiste (beginnt links vorne)
    led_zones={0x04: [0], 0x01: [1], 0x0A: list(range(2, 13))},
)

MODELS = {m.pid: m for m in (BASILISK_V3,)}

USER_MODEL_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                              "razer-manager", "models")


def model_to_dict(m: Model) -> dict:
    return {"format": "razer-manager-modell", "version": 1, "pid": f"{m.pid:04x}", "name": m.name,
            "transaction_id": f"{m.transaction_id:02x}", "dpi_max": m.dpi_max, "max_stages": m.max_stages,
            "profiles": m.profiles, "polling_rates": m.polling_rates, "scroll_features": m.scroll_features,
            "buttons": [{"id": f"{b.id:02x}", "name": b.name, "factory": b.factory.hex()} for b in m.buttons],
            "zones": {f"{z:02x}": n for z, n in m.zones.items()},
            "led_count": m.led_count, "led_zones": {f"{z:02x}": idx for z, idx in m.led_zones.items()}}


def model_from_dict(d: dict) -> Model:
    return Model(
        pid=int(d["pid"], 16), name=d["name"], transaction_id=int(d.get("transaction_id", "1f"), 16),
        dpi_max=int(d.get("dpi_max", 20000)), max_stages=int(d.get("max_stages", 5)),
        profiles=int(d.get("profiles", 1)),
        buttons=[ButtonInfo(int(b["id"], 16), b["name"], bytes.fromhex(b["factory"])) for b in d.get("buttons", [])],
        zones={int(z, 16): n for z, n in d.get("zones", {}).items()},
        polling_rates=[int(x) for x in d.get("polling_rates", [1000, 500, 125])],
        scroll_features=bool(d.get("scroll_features", False)),
        led_count=int(d.get("led_count", 0)),
        led_zones={int(z, 16): [int(i) for i in idx] for z, idx in d.get("led_zones", {}).items()})


def load_user_models():
    """Selbst angelernte Modelle (Lernmodus) laden – sie haben Vorrang vor den eingebauten."""
    try:
        names = sorted(os.listdir(USER_MODEL_DIR))
    except OSError:
        return
    for fn in names:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(USER_MODEL_DIR, fn)) as f:
                m = model_from_dict(json.load(f))
            MODELS[m.pid] = m
        except (OSError, ValueError, KeyError, TypeError):
            continue


load_user_models()


# ---------------------------------------------------------------------------
# Tastenaktionen
# ---------------------------------------------------------------------------

MOUSE_BUTTONS = {
    0x01: "Linksklick", 0x02: "Rechtsklick", 0x03: "Mittelklick",
    0x04: "Zurück (Maustaste 4)", 0x05: "Vorwärts (Maustaste 5)",
    0x09: "Scrollen hoch", 0x0A: "Scrollen runter",
    0x68: "Scrollen links", 0x69: "Scrollen rechts",
}

DPI_OPS = {0x01: "DPI-Stufe hoch", 0x02: "DPI-Stufe runter", 0x06: "DPI-Stufen durchschalten", 0x05: "Sniper (DPI halten)"}

MEDIA_KEYS = {
    0x00E9: "Lauter", 0x00EA: "Leiser", 0x00E2: "Stumm",
    0x00CD: "Play / Pause", 0x00B5: "Nächster Titel", 0x00B6: "Vorheriger Titel", 0x00B7: "Stopp",
    0x006F: "Bildschirm heller", 0x0070: "Bildschirm dunkler",
    0x0192: "Taschenrechner", 0x018A: "E-Mail", 0x0194: "Dateimanager",
    0x0223: "Browser: Startseite", 0x0224: "Browser: Zurück", 0x0225: "Browser: Vorwärts",
    0x0227: "Browser: Neu laden", 0x0221: "Suche",
}

ACT_DISABLED, ACT_MOUSE, ACT_KEY, ACT_DPI, ACT_SCROLLMODE, ACT_MEDIA, ACT_TURBO_MOUSE, ACT_PROFILE = (
    0x00, 0x01, 0x02, 0x06, 0x07, 0x0A, 0x0E, 0x12)


@dataclass
class Action:
    """Belegung einer Taste, so wie die Firmware sie speichert."""
    type: int
    params: bytes = b""

    def encode(self) -> bytes:
        return bytes([self.type, len(self.params)]) + self.params

    @classmethod
    def decode(cls, data: bytes) -> "Action":
        n = data[1]
        return cls(data[0], bytes(data[2:2 + n]))

    # --- Konstruktoren ---------------------------------------------------
    @classmethod
    def disabled(cls):
        return cls(ACT_DISABLED)

    @classmethod
    def mouse(cls, btn: int):
        return cls(ACT_MOUSE, bytes([btn]))

    @classmethod
    def turbo_mouse(cls, btn: int, rate: int = 0x14):
        return cls(ACT_TURBO_MOUSE, bytes([btn]) + rate.to_bytes(2, "big"))

    @classmethod
    def key(cls, mods: int, usage: int):
        return cls(ACT_KEY, bytes([mods & 0xFF, usage & 0xFF]))

    @classmethod
    def media(cls, usage: int):
        return cls(ACT_MEDIA, usage.to_bytes(2, "big"))

    @classmethod
    def dpi(cls, op: int, value: int = 400):
        if op == 0x05:
            v = value.to_bytes(2, "big")
            return cls(ACT_DPI, bytes([0x05]) + v + v)
        return cls(ACT_DPI, bytes([op]))

    @classmethod
    def scroll_mode_toggle(cls):
        return cls(ACT_SCROLLMODE, bytes([0x04]))

    @classmethod
    def profile_cycle(cls):
        return cls(ACT_PROFILE, bytes([0x01]))

    def describe(self, keyname=None) -> str:
        t, p = self.type, self.params
        if t == ACT_DISABLED:
            return "Deaktiviert"
        if t == ACT_MOUSE and p:
            return MOUSE_BUTTONS.get(p[0], f"Maustaste {p[0]:#04x}")
        if t == ACT_TURBO_MOUSE and p:
            return MOUSE_BUTTONS.get(p[0], f"Maustaste {p[0]:#04x}") + " (wiederholend)"
        if t == ACT_KEY and len(p) >= 2:
            return keyname(p[0], p[1]) if keyname else f"Taste {p[1]:#04x} (Mod {p[0]:#04x})"
        if t == ACT_MEDIA and len(p) >= 2:
            u = int.from_bytes(p[:2], "big")
            return "Medien: " + MEDIA_KEYS.get(u, f"{u:#06x}")
        if t == ACT_DPI and p:
            if p[0] == 0x05 and len(p) >= 3:
                return f"Sniper: {int.from_bytes(p[1:3], 'big')} DPI halten"
            return DPI_OPS.get(p[0], f"DPI-Funktion {p[0]:#04x}")
        if t == ACT_SCROLLMODE:
            return "Scrollmodus umschalten (frei / rastend)"
        if t == ACT_PROFILE:
            return "Profil wechseln"
        return f"Andere Funktion ({self.encode().hex()})"


# ---------------------------------------------------------------------------
# Gerätesuche
# ---------------------------------------------------------------------------

@dataclass
class FoundDevice:
    pid: int
    name: str
    control: str            # hidraw mit 90-Byte-Feature-Report
    events: str | None      # hidraw, über das die Maus DPI-Änderungen meldet
    usb_path: str
    model: Model | None = None
    mouse: str | None = None  # hidraw mit den normalen Maus-Reports (Klicks)
    keys: str | None = None   # hidraw, über das die Maus Tastatur-Tasten sendet


def _read(path: str, binary=False):
    try:
        with open(path, "rb" if binary else "r") as f:
            return f.read()
    except OSError:
        return b"" if binary else ""


def find_devices() -> list[FoundDevice]:
    groups: dict[str, dict] = {}
    for node in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent = _read(os.path.join(node, "device/uevent"))
        info = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
        hid_id = info.get("HID_ID", "")
        try:
            _bus, vid, pid = (int(x, 16) for x in hid_id.split(":"))
        except ValueError:
            continue
        if vid != RAZER_VID:
            continue
        phys = info.get("HID_PHYS", "")
        usb_path = phys.rsplit("/", 1)[0]
        desc = _read(os.path.join(node, "device/report_descriptor"), binary=True)
        g = groups.setdefault(usb_path, {"pid": pid, "name": info.get("HID_NAME", "Razer"),
                                          "control": None, "events": None, "mouse": None, "keys": None})
        dev = "/dev/" + os.path.basename(node)
        if b"\x95\x5a\xb1" in desc and g["control"] is None:
            g["control"] = dev
        if b"\x85\x05\x09\x03" in desc and g["events"] is None:
            g["events"] = dev
        if desc.startswith(b"\x05\x01\x09\x02") and g["mouse"] is None:
            g["mouse"] = dev
        if desc.startswith(b"\x05\x01\x09\x06\xa1\x01\x05\x07") and g["keys"] is None:
            g["keys"] = dev   # Boot-Tastatur ohne Report-ID (Interface 2)
    out = []
    for usb_path, g in groups.items():
        if g["control"]:
            out.append(FoundDevice(g["pid"], g["name"], g["control"], g["events"], usb_path,
                                   MODELS.get(g["pid"]), g["mouse"], g["keys"]))
    return out


# ---------------------------------------------------------------------------
# Gerät
# ---------------------------------------------------------------------------

@dataclass
class DpiStages:
    active: int                       # 1-basiert
    stages: list[tuple[int, int]] = field(default_factory=list)  # (x, y)


class RazerMouse:
    def __init__(self, found: FoundDevice):
        self.found = found
        self.model = found.model or Model(found.pid, found.name, 0x1F, 20000, 5, 1, [], {}, [1000, 500, 125], False)
        self.lock = threading.Lock()
        try:
            self.fd = os.open(found.control, os.O_RDWR)
        except PermissionError as e:
            raise RazerError(
                f"Keine Berechtigung für {found.control}. Bitte die udev-Regel installieren "
                "(install.sh) und die Maus neu einstecken.") from e

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    # --- Rohprotokoll -----------------------------------------------------
    def _packet(self, cls: int, cmd: int, size: int, args: bytes) -> bytes:
        r = bytearray(90)
        r[1] = self.model.transaction_id
        r[5] = size
        r[6] = cls
        r[7] = cmd
        r[8:8 + len(args)] = args
        crc = 0
        for b in r[2:88]:
            crc ^= b
        r[88] = crc
        return bytes(r)

    def command(self, cls: int, cmd: int, size: int, args: bytes | list = b"", check=True) -> bytes:
        """Sendet einen Befehl und liefert die 80 Argument-Bytes der Antwort."""
        args = bytes(args)
        status, matched = STATUS_TIMEOUT, False
        resp = bytearray(91)
        # self.lock: Threads dieses Programms; flock: andere Programme (z. B. CLI neben der Tray-App).
        # Die Maus hat nur EINEN Antwortspeicher – ohne Sperre liest man sonst fremde Antworten.
        with self.lock:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
            try:
                for attempt in range(4):
                    fcntl.ioctl(self.fd, HIDIOCSFEATURE(91), b"\x00" + self._packet(cls, cmd, size, args))
                    time.sleep(0.006)
                    matched = False
                    for _ in range(40):
                        fcntl.ioctl(self.fd, HIDIOCGFEATURE(91), resp, True)
                        status = resp[1]
                        matched = resp[7] == cls and resp[8] == cmd
                        if status != STATUS_BUSY and matched:
                            break
                        time.sleep(0.005)
                    if not matched:
                        continue            # fremde/veraltete Antwort -> Befehl wiederholen
                    if status == STATUS_OK or not check:
                        return bytes(resp[9:89])
                    if status in (STATUS_UNSUPPORTED, STATUS_FAIL):
                        break
            finally:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        if not check:
            return bytes(resp[9:89])
        if not matched:
            raise RazerError(f"Befehl {cls:#04x}/{cmd:#04x}: keine passende Antwort der Maus")
        raise RazerError(f"Befehl {cls:#04x}/{cmd:#04x}: {STATUS_TEXT.get(status, status)}")

    # --- Info -------------------------------------------------------------
    def firmware(self) -> str:
        r = self.command(0x00, 0x81, 0x02)
        return f"v{r[0]}.{r[1]}"

    def serial(self) -> str:
        r = self.command(0x00, 0x82, 0x16)
        return bytes(r[:22]).split(b"\x00")[0].decode(errors="replace")

    # --- Onboard-Profile (welche die Profiltaste durchschaltet) ------------------------
    def enabled_profiles(self) -> list[int]:
        """Aktivierte Onboard-Profile. Antwort 05/81: [Anzahl Plätze, Profil-IDs …]."""
        try:
            r = self.command(0x05, 0x81, 0x10)
        except RazerError:
            return [1]
        ids = [b for b in r[1:1 + max(1, r[0])] if 1 <= b <= self.model.profiles]
        return sorted(set(ids)) or [1]

    def _profile_content(self, p: int) -> dict:
        return {"stages": self.get_stages(p), "buttons": {b.id: self.get_button(p, b.id) for b in self.model.buttons},
                "scroll": self.get_scroll(p) if self.model.scroll_features else None}

    def _write_profile_content(self, p: int, c: dict):
        self.set_stages(p, c["stages"])
        for bid, a in c["buttons"].items():
            self.set_button(p, bid, a)
        if c["scroll"] is not None:
            self.set_scroll(p, **c["scroll"])

    def enable_profile(self, p: int):
        """Profil für die Profiltaste aktivieren (05/02). Inhalt bleibt erhalten."""
        if p in self.enabled_profiles():
            return
        content = self._profile_content(p)
        self.command(0x05, 0x02, 0x10, [p])
        self._write_profile_content(p, content)

    def disable_profile(self, p: int):
        """Profil aus der Profiltaste nehmen (05/03). Profil 1 bleibt immer aktiv."""
        if p == 1 or p not in self.enabled_profiles():
            return
        self.command(0x05, 0x03, 0x10, [p])

    def detect_live_profile(self, candidates: list[int]) -> int | None:
        """Welches Onboard-Profil steckt gerade im Live-Speicher? Punktvergleich von Stufen, Scrollrad, Tasten.

        Liefert None, wenn zwei Profile gleich gut passen (z. B. identische Profile)."""
        if len(candidates) == 1:
            return candidates[0]
        live = self._profile_content(0)
        scores = []
        for p in candidates:
            c = self._profile_content(p)
            sc = 3 * (c["stages"].stages == live["stages"].stages) + 2 * (c["scroll"] == live["scroll"])
            sc += sum(c["buttons"][b].encode() == live["buttons"][b].encode() for b in c["buttons"])
            scores.append((sc, p))
        scores.sort(reverse=True)
        return scores[0][1] if scores[0][0] - scores[1][0] >= 2 else None

    def active_profile(self) -> int:
        try:
            p = self.command(0x05, 0x80, 0x02)[0]
            return p if 1 <= p <= self.model.profiles else 1
        except RazerError:
            return 1

    # --- DPI --------------------------------------------------------------
    def get_dpi(self) -> tuple[int, int]:
        r = self.command(0x04, 0x85, 0x07, [0x00])
        return int.from_bytes(r[1:3], "big"), int.from_bytes(r[3:5], "big")

    def set_dpi(self, x: int, y: int | None = None):
        y = x if y is None else y
        self.command(0x04, 0x05, 0x07, bytes([0x00]) + x.to_bytes(2, "big") + y.to_bytes(2, "big"))

    def get_stages(self, profile: int) -> DpiStages:
        r = self.command(0x04, 0x86, 0x26, [profile])
        active, count = r[1], r[2]
        stages = []
        for i in range(min(count, self.model.max_stages)):
            o = 3 + i * 7
            stages.append((int.from_bytes(r[o + 1:o + 3], "big"), int.from_bytes(r[o + 3:o + 5], "big")))
        return DpiStages(active, stages)

    def set_stages(self, profile: int, st: DpiStages):
        if not 1 <= len(st.stages) <= self.model.max_stages:
            raise RazerError("Ungültige Anzahl DPI-Stufen")
        active = max(1, min(st.active, len(st.stages)))
        args = bytearray([profile, active, len(st.stages)])
        for i, (x, y) in enumerate(st.stages):
            x = max(100, min(self.model.dpi_max, x))
            y = max(100, min(self.model.dpi_max, y))
            args += bytes([i + 1]) + x.to_bytes(2, "big") + y.to_bytes(2, "big") + b"\x00\x00"
        self.command(0x04, 0x06, 0x26, args)

    # --- Abfragerate --------------------------------------------------------
    _POLL = {1000: 0x01, 500: 0x02, 125: 0x08}

    def get_polling_rate(self) -> int:
        code = self.command(0x00, 0x85, 0x01)[0]
        return {v: k for k, v in self._POLL.items()}.get(code, 1000)

    def set_polling_rate(self, hz: int):
        self.command(0x00, 0x05, 0x01, [self._POLL[hz]])

    # --- Tasten -----------------------------------------------------------
    def get_button(self, profile: int, button: int, layer: int = 0) -> Action:
        r = self.command(0x02, 0x8C, 0x0A, [profile, button, layer])
        return Action.decode(r[3:])

    def set_button(self, profile: int, button: int, action: Action, layer: int = 0):
        payload = bytes([profile, button, layer]) + action.encode()
        self.command(0x02, 0x0C, 0x0A, payload)

    # --- Scrollrad --------------------------------------------------------
    def get_scroll(self, profile: int) -> dict:
        return {
            "free_spin": bool(self.command(0x02, 0x94, 0x02, [profile])[1]),
            "acceleration": bool(self.command(0x02, 0x96, 0x02, [profile])[1]),
            "smart_reel": bool(self.command(0x02, 0x97, 0x02, [profile])[1]),
        }

    def set_scroll(self, profile: int, free_spin=None, acceleration=None, smart_reel=None):
        if free_spin is not None:
            self.command(0x02, 0x14, 0x02, [profile, int(free_spin)])
        if acceleration is not None:
            self.command(0x02, 0x16, 0x02, [profile, int(acceleration)])
        if smart_reel is not None:
            self.command(0x02, 0x17, 0x02, [profile, int(smart_reel)])

    # --- Beleuchtung -------------------------------------------------------
    # Atmen/Reaktiv lehnt die Basilisk V3 per Hardware-Befehl ab (getestet) – nur diese gehen:
    EFFECTS = ["Aus", "Statisch", "Spektrum", "Welle"]

    def get_brightness(self, zone: int) -> int:
        return self.command(0x0F, 0x84, 0x03, [0x01, zone])[2]

    def set_brightness(self, zone: int, value: int):
        self.command(0x0F, 0x04, 0x03, [0x01, zone, max(0, min(255, value))])

    # Tempo 1 (langsam) … 10 (schnell) -> Firmware-Wert (kleiner = schneller, Werkseinstellung 0x28 = Tempo 5)
    SPEED_BYTES = [0x70, 0x60, 0x50, 0x40, 0x28, 0x20, 0x18, 0x10, 0x0C, 0x08]

    @classmethod
    def speed_byte(cls, speed: int) -> int:
        return cls.SPEED_BYTES[max(1, min(10, int(speed))) - 1]

    @classmethod
    def speed_from_byte(cls, b: int) -> int:
        return min(range(10), key=lambda i: abs(cls.SPEED_BYTES[i] - b)) + 1 if b else 5

    def get_effect(self, zone: int) -> dict:
        r = self.command(0x0F, 0x82, 0x0C, [0x01, zone])
        name = {0: "Aus", 1: "Statisch", 3: "Spektrum", 4: "Welle"}.get(r[2], "Spektrum")
        color = tuple(r[6:9]) if r[2] == 1 and r[5] >= 1 else (0, 255, 0)
        speed = self.speed_from_byte(r[4]) if r[2] in (3, 4) else 5
        return {"effect": name, "color": color, "direction": r[3] if r[2] == 4 else 1, "speed": speed}

    def set_effect(self, zone: int, effect: str, color=(0, 255, 0), direction: int = 1, store: bool = True,
                   speed: int = 5):
        """store=False: nur anzeigen, nicht in der Maus speichern (schont den Flash bei häufigen Wechseln)."""
        z = [0x01 if store else 0x00, zone]
        if effect == "Aus":
            self.command(0x0F, 0x02, 0x06, z + [0x00])
        elif effect == "Statisch":
            self.command(0x0F, 0x02, 0x09, z + [0x01, 0x00, 0x00, 0x01, *color])
        elif effect == "Spektrum":
            self.command(0x0F, 0x02, 0x06, z + [0x03, 0x01, self.speed_byte(speed)])
        elif effect == "Welle":
            self.command(0x0F, 0x02, 0x06, z + [0x04, direction, self.speed_byte(speed)])
        else:
            raise RazerError(f"Effekt {effect} wird von diesem Gerät nicht unterstützt")

    def set_custom_frame(self, colors: list[tuple[int, int, int]]):
        """Setzt jede LED einzeln (Software-Effekte). Wirkt bis zum nächsten Effekt-Befehl."""
        n = self.model.led_count
        rgb = bytearray()
        for i in range(n):
            r, g, b = colors[i] if i < len(colors) else (0, 0, 0)
            rgb += bytes((max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b)))))
        self.command(0x0F, 0x03, 5 + len(rgb), bytes([0, 0, 0, 0, n - 1]) + rgb)

    def enable_custom_frame(self):
        self.command(0x0F, 0x02, 0x06, [0x00, 0x00, 0x08])

    def black_frame(self):
        """Alle LEDs aus, ohne den gespeicherten Effekt zu verändern."""
        self.set_custom_frame([(0, 0, 0)] * self.model.led_count)
        self.enable_custom_frame()

    # --- Profil live laden --------------------------------------------------------
    def apply_profile_live(self, profile: int):
        """Kopiert DPI-Stufen, Tasten und Scrollrad eines Onboard-Profils in den Live-Speicher (Profil 0).

        Damit lässt sich ein Profil aktivieren, ohne das Onboard-Profil umzuschalten.
        """
        self.set_stages(0, self.get_stages(profile))
        for b in self.model.buttons:
            self.set_button(0, b.id, self.get_button(profile, b.id))
        if self.model.scroll_features:
            self.set_scroll(0, **self.get_scroll(profile))
        st = self.get_stages(profile)
        if st.stages:
            self.set_dpi(*st.stages[max(1, min(st.active, len(st.stages))) - 1])

    # --- Sicherung ------------------------------------------------------------
    def snapshot(self) -> dict:
        """Liest alles Auslesbare aus allen Profilen (für Sicherung/Export)."""
        data = {"model": self.model.name, "pid": self.model.pid, "serial": self.serial(),
                "firmware": self.firmware(), "polling_rate": self.get_polling_rate(), "profiles": {}}
        for p in range(1, self.model.profiles + 1):
            st = self.get_stages(p)
            prof = {"dpi_active": st.active, "dpi_stages": st.stages, "buttons": {}}
            for b in self.model.buttons:
                prof["buttons"][f"{b.id:#04x}"] = self.get_button(p, b.id).encode().hex()
            if self.model.scroll_features:
                prof["scroll"] = self.get_scroll(p)
            data["profiles"][str(p)] = prof
        return data

    def restore(self, data: dict, profiles: list[int] | None = None):
        active = self.active_profile()
        for p_str, prof in data.get("profiles", {}).items():
            p = int(p_str)
            if profiles and p not in profiles:
                continue
            targets = [p, 0] if p == active else [p]
            self.set_stages(p, DpiStages(prof["dpi_active"], [tuple(s) for s in prof["dpi_stages"]]))
            for bid, hexa in prof.get("buttons", {}).items():
                for t in targets:
                    self.set_button(t, int(bid, 16), Action.decode(bytes.fromhex(hexa)))
            if "scroll" in prof and self.model.scroll_features:
                self.set_scroll(p, **prof["scroll"])
        if "polling_rate" in data:
            self.set_polling_rate(int(data["polling_rate"]))


# ---------------------------------------------------------------------------
# Ereignisse der Maus (DPI-Wechsel per Taste, Scrollmodus)
# ---------------------------------------------------------------------------

def parse_event(report: bytes) -> tuple[str, object] | None:
    if len(report) >= 6 and report[0] == 0x05 and report[1] == 0x02:
        return "dpi", (int.from_bytes(report[2:4], "big"), int.from_bytes(report[4:6], "big"))
    if len(report) >= 3 and report[0] == 0x05 and report[1] == 0x39:
        return "free_spin", bool(report[2])
    return None
