# SPDX-License-Identifier: GPL-3.0-or-later
"""Ambilight: Die Maus leuchtet in den Farben des Bildschirms.

Wayland erlaubt das Mitlesen des Bildschirms nur über das ScreenCast-Portal (KDE fragt einmal,
welcher Bildschirm geteilt werden darf; mit „Merken“ danach nicht mehr). Das Bild kommt als
PipeWire-Videostrom und wird mit GStreamer auf 32×18 Pixel verkleinert – das reicht für Farben
und kostet kaum Rechenzeit.
"""
from __future__ import annotations

import secrets
import threading
import time

try:
    import numpy as np
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, GLib, Gst
    _OK = True
except (ImportError, ValueError):
    _OK = False

W, H = 32, 18
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SC = "org.freedesktop.portal.ScreenCast"


def available() -> bool:
    if not _OK:
        return False
    Gst.init(None)
    return all(Gst.ElementFactory.find(e) for e in ("pipewiresrc", "videoconvert", "videoscale", "appsink"))


class AmbilightCapture(threading.Thread):
    def __init__(self, restore_token: str = ""):
        super().__init__(daemon=True)
        self.restore_token = restore_token
        self.new_token: str | None = None
        self.state = "startet"          # startet | wartet auf Freigabe | läuft | Fehler: …
        self.frame = None               # numpy (H, W, 3) float, geglättet
        self._stop = threading.Event()
        self._pipeline = None

    # --- Portal ------------------------------------------------------------------
    def _request(self, bus, ctx, method: str, args, sig: str, timeout: float = 180.0):
        """Portal-Methode aufrufen und auf das Response-Signal warten."""
        token = "rm" + secrets.token_hex(6)
        sender = bus.get_unique_name()[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        result = {}

        def on_response(_c, _s, _p, _i, _n, params):
            code, res = params.unpack()
            result["code"], result["res"] = code, res

        sub = bus.signal_subscribe(PORTAL, "org.freedesktop.portal.Request", "Response", path, None,
                                   Gio.DBusSignalFlags.NO_MATCH_RULE, on_response)
        try:
            opts = dict(args[-1]); opts["handle_token"] = GLib.Variant("s", token)
            params = GLib.Variant(sig, (*args[:-1], opts))
            bus.call_sync(PORTAL, PORTAL_PATH, SC, method, params, GLib.VariantType("(o)"),
                          Gio.DBusCallFlags.NONE, -1, None)
            end = time.monotonic() + timeout
            while "code" not in result and time.monotonic() < end and not self._stop.is_set():
                ctx.iteration(False) or time.sleep(0.02)
        finally:
            bus.signal_unsubscribe(sub)
        if "code" not in result:
            raise RuntimeError("keine Antwort vom Bildschirmfreigabe-Dienst")
        if result["code"] != 0:
            raise PermissionError("Bildschirmfreigabe abgelehnt")
        return result["res"]

    def _open_stream(self) -> tuple[int, int]:
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = self._request(bus, ctx, "CreateSession",
                                ({"session_handle_token": GLib.Variant("s", "rms" + secrets.token_hex(4))},),
                                "(a{sv})", 20)
            session = res["session_handle"]
            opts = {"types": GLib.Variant("u", 1), "multiple": GLib.Variant("b", False),
                    "cursor_mode": GLib.Variant("u", 1), "persist_mode": GLib.Variant("u", 2)}
            if self.restore_token:
                opts["restore_token"] = GLib.Variant("s", self.restore_token)
            self._request(bus, ctx, "SelectSources", (session, opts), "(oa{sv})", 20)
            self.state = "wartet auf Freigabe"
            res = self._request(bus, ctx, "Start", (session, "", {}), "(osa{sv})", 300)
            if res.get("restore_token"):
                self.new_token = res["restore_token"]
            streams = res.get("streams") or []
            if not streams:
                raise RuntimeError("kein Bildschirm ausgewählt")
            node = streams[0][0]
            reply, fds = bus.call_with_unix_fd_list_sync(
                PORTAL, PORTAL_PATH, SC, "OpenPipeWireRemote", GLib.Variant("(oa{sv})", (session, {})),
                GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None)
            fd = fds.get(reply.unpack()[0])
            self._bus, self._session = bus, session
            return fd, node
        finally:
            ctx.pop_thread_default()

    # --- Video ---------------------------------------------------------------------
    def run(self):
        try:
            Gst.init(None)
            fd, node = self._open_stream()
            self._pipeline = Gst.parse_launch(
                f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=1000 ! "
                f"videorate max-rate=20 drop-only=true ! videoconvert ! videoscale ! "
                f"video/x-raw,format=RGB,width={W},height={H} ! appsink name=sink max-buffers=1 drop=true sync=false")
            sink = self._pipeline.get_by_name("sink")
            self._pipeline.set_state(Gst.State.PLAYING)
            self.state = "läuft"
            while not self._stop.is_set():
                sample = sink.emit("try-pull-sample", 200 * Gst.MSECOND)
                if sample is None:
                    continue
                buf = sample.get_buffer()
                ok, info = buf.map(Gst.MapFlags.READ)
                if not ok:
                    continue
                try:
                    caps = sample.get_caps().get_structure(0)
                    w, h = caps.get_value("width"), caps.get_value("height")
                    stride = len(info.data) // h
                    arr = np.frombuffer(info.data, dtype=np.uint8).reshape(h, stride)[:, :w * 3]
                    img = arr.reshape(h, w, 3).astype(np.float32)
                finally:
                    buf.unmap(info)
                self.frame = img if self.frame is None or self.frame.shape != img.shape else \
                    self.frame * 0.4 + img * 0.6
        except PermissionError as e:
            self.state = f"Fehler: {e}"
        except Exception as e:  # noqa: BLE001 – Portal/GStreamer können vieles melden
            self.state = f"Fehler: {e}"
        finally:
            if self._pipeline:
                self._pipeline.set_state(Gst.State.NULL)

    def stop(self):
        self._stop.set()
        try:
            if getattr(self, "_session", None):
                self._bus.call_sync(PORTAL, self._session, "org.freedesktop.portal.Session", "Close", None,
                                    None, Gio.DBusCallFlags.NONE, 1000, None)
        except Exception:  # noqa: BLE001
            pass

    # --- Farben für die LEDs ------------------------------------------------------------
    @staticmethod
    def _boost(c):
        """Etwas mehr Sättigung, damit dunkle/blasse Bilder auf den LEDs nicht grau wirken."""
        r, g, b = c
        mx = max(r, g, b)
        if mx < 1:
            return (0.0, 0.0, 0.0)
        mn = min(r, g, b)
        sat = 1.4
        return tuple(max(0.0, min(255.0, mx - (mx - x) * sat)) if mx > mn else x for x in (r, g, b))

    def led_colors(self, model) -> list[tuple] | None:
        f = self.frame
        if f is None:
            return None
        h, w, _ = f.shape
        out = [(0.0, 0.0, 0.0)] * model.led_count
        mean = lambda a: tuple(float(x) for x in a.reshape(-1, 3).mean(axis=0))  # noqa: E731
        for i in model.led_zones.get(0x04, []):                      # Logo: ganzer Bildschirm
            out[i] = self._boost(mean(f))
        for i in model.led_zones.get(0x01, []):                      # Mausrad: oben Mitte
            out[i] = self._boost(mean(f[: max(1, h // 3), w // 3: 2 * w // 3]))
        strip = model.led_zones.get(0x0A, [])
        d = 3                                                        # Randbreite in Pixeln
        for k, i in enumerate(strip):
            p = k / max(1, len(strip) - 1)
            if p < 1 / 3:                                            # linker Rand, oben -> unten
                y = int(p * 3 * (h - d)); region = f[y:y + d, :d]
            elif p < 2 / 3:                                          # unterer Rand, links -> rechts
                x = int((p - 1 / 3) * 3 * (w - d)); region = f[h - d:, x:x + d]
            else:                                                    # rechter Rand, unten -> oben
                y = int((1 - (p - 2 / 3) * 3) * (h - d)); region = f[y:y + d, w - d:]
            out[i] = self._boost(mean(region))
        return out
