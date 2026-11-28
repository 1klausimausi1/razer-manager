# SPDX-License-Identifier: GPL-3.0-or-later
"""Übersetzung der Oberfläche (Deutsch / English).

Die Programmtexte sind deutsch. Ist Englisch eingestellt, übersetzt `tr()` jeden angezeigten Text:
erst als Ganzes (EN), sonst Stück für Stück (FRAGMENTS, für zusammengesetzte Meldungen).
Interne Werte (Einstellungen, Effekt-Schlüssel) werden nie übersetzt – nur, was angezeigt wird.
"""
from __future__ import annotations

import json
import os
import re

from .i18n_en import EN, FRAGMENTS

_lang: str | None = None
_frag_re = None


def _config_language() -> str:
    path = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                        "razer-manager", "settings.json")
    try:
        with open(path) as f:
            return json.load(f).get("language", "auto")
    except (OSError, ValueError):
        return "auto"


def system_language() -> str:
    for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = os.environ.get(var, "")
        if val:
            return "de" if val.lower().startswith("de") else "en"
    return "en"


def language() -> str:
    global _lang
    if _lang is None:
        pref = _config_language()
        _lang = pref if pref in ("de", "en") else system_language()
    return _lang


def set_language(lang: str):
    global _lang
    _lang = lang if lang in ("de", "en") else system_language()


def _fragments():
    global _frag_re
    if _frag_re is None:
        items = sorted(FRAGMENTS.items(), key=lambda kv: -len(kv[0]))
        _frag_re = [(re.compile((r"\b" if k[:1].isalnum() else "") + re.escape(k) + (r"\b" if k[-1:].isalnum() else "")),
                     v) for k, v in items]
    return _frag_re


def _tr_line(line: str) -> str:
    if not line.strip():
        return line
    if line in EN:
        return EN[line]
    # Einrückung / Pfeil / Aufzählungszeichen abtrennen
    m = re.match(r"^(\s*(?:→|⚙|•|⚠|✔|✓|⏺|⏹|▶|◀)?\s*)(.*?)(\s*)$", line, re.S)
    pre, core, post = m.group(1), m.group(2), m.group(3)
    if core in EN:
        return pre + EN[core] + post
    if "  ·  " in core:      # zusammengesetzte Einträge („kurz  ·  lang: …“) Teil für Teil übersetzen
        return pre + "  ·  ".join(_tr_line(part) for part in core.split("  ·  ")) + post
    out = core
    for rx, rep in _fragments():
        out = rx.sub(rep, out)
    return pre + out + post


def tr(text):
    """Text für die Anzeige übersetzen (bei Deutsch unverändert)."""
    if not isinstance(text, str) or not text or language() == "de":
        return text
    if text in EN:
        return EN[text]
    return "\n".join(_tr_line(line) for line in text.split("\n"))
