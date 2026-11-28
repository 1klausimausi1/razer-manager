# SPDX-License-Identifier: GPL-3.0-or-later
"""Abfrageraten- und Sensor-Test: misst, wie oft und wie gleichmäßig die Maus Bewegungsdaten sendet."""
from __future__ import annotations

import math
import os
import select
import statistics
import struct
import time


def measure(path: str, seconds: float = 5.0, progress=None) -> dict:
    """Liest `seconds` lang die Maus-Reports. Die Maus sollte dabei gleichmäßig bewegt werden."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    stamps: list[float] = []
    speeds: list[float] = []
    try:
        end = time.monotonic() + seconds
        while (now := time.monotonic()) < end:
            r, _, _ = select.select([fd], [], [], 0.05)
            if not r:
                continue
            while True:  # alles Angekommene sofort abholen
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    break
                if len(data) >= 8:
                    dx, dy = struct.unpack_from("<hh", data, 4)
                    if dx or dy:
                        stamps.append(time.monotonic())
                        speeds.append(math.hypot(dx, dy))
            if progress:
                progress(1 - (end - now) / seconds)
    finally:
        os.close(fd)
    return analyse(stamps, speeds)


def analyse(stamps: list[float], speeds: list[float]) -> dict:
    res = {"reports": len(stamps)}
    if len(stamps) < 200:
        res["error"] = "Zu wenig Bewegung erkannt – bitte die Maus während des Tests zügig im Kreis bewegen."
        return res
    gaps = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
    moving = [g for g in gaps if g < 20]           # Pausen (Maus steht) nicht mitzählen
    if len(moving) < 100:
        res["error"] = "Die Bewegung war zu ungleichmäßig – bitte durchgehend bewegen."
        return res
    med = statistics.median(moving)
    rate = 1000 / med if med else 0
    nominal = min((125, 500, 1000, 2000, 4000, 8000), key=lambda r: abs(r - rate))
    expected = 1000 / nominal
    within = sum(1 for g in moving if abs(g - expected) <= expected * 0.5) / len(moving)
    dropouts = sum(1 for g in moving if g > expected * 2.5)
    res.update({
        "rate_hz": round(rate), "nominal_hz": nominal,
        "mean_hz": round(1000 / statistics.mean(moving)),
        "jitter_ms": round(statistics.pstdev(moving), 3),
        "within_pct": round(within * 100, 1),
        "dropouts": dropouts,
        "max_counts": round(max(speeds)),
    })
    return res


def verdict(res: dict, configured_hz: int) -> str:
    if "error" in res:
        return res["error"]
    lines = [f"Gemessene Abfragerate: {res['rate_hz']} Hz (eingestellt: {configured_hz} Hz)",
             f"Gleichmäßigkeit: {res['within_pct']} % der Abstände im Soll, Schwankung ±{res['jitter_ms']} ms",
             f"Aussetzer (Lücken > 2,5× Soll während der Bewegung): {res['dropouts']}",
             f"Ausgewertete Bewegungs-Reports: {res['reports']}"]
    ok = res["nominal_hz"] == configured_hz and res["within_pct"] >= 85
    lines.append("")
    lines.append("✔ Alles in Ordnung." if ok else
                 "⚠ Auffällig. Mögliche Ursachen: USB-Hub, Energiesparmodus des USB-Ports, hohe Systemlast "
                 "oder die Maus wurde zu langsam bewegt.")
    lines.append("Hinweis: Gemessen wird im Programm, kleine Schwankungen (< 0,3 ms) kommen vom Betriebssystem.")
    return "\n".join(lines)
