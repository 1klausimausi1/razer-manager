# Changelog

## 1.0.0 – 2026-11-28

First public release. / Erste öffentliche Version.

Developed with AI assistance: most of the code was written by Claude (Anthropic) and tested by the maintainer
on a Razer Basilisk V3. / Mit KI-Unterstützung entwickelt: Der Großteil des Codes stammt von Claude (Anthropic),
getestet vom Maintainer an einer Razer Basilisk V3.

### Features
- Works **without a kernel module** – compatible with **Secure Boot** (talks to the mouse via `/dev/hidraw`).
- Razer Basilisk V3 (1532:0099) fully supported; other models can be added with the **learning mode**.
- DPI stages (1–5, 100–26000 DPI, separate X/Y), polling rate, live DPI display and on-screen display (KDE OSD).
- On-device button remapping for all 13 buttons: mouse buttons (incl. turbo), keyboard keys and combinations,
  media keys, DPI functions, sniper with its own DPI, scroll mode, profile switch, disable.
- **PC actions & macros**: start programs/commands, screenshots, lock screen, KDE window actions, typed macros
  (text, key combos, pauses); **short press / long press** for two actions per button.
- Scroll wheel: free spin, acceleration, smart reel.
- Lighting: hardware effects (static, spectrum, wave with speed) and software effects (breathing, reactive,
  rainbow wave, starlight, chaser, **music visualizer**, **ambilight**); DPI stage colors, sniper color,
  blink on notifications, lights off while the screen is locked.
- **Onboard profiles**: choose which of the 5 profiles the profile button cycles through; profile switches
  are detected and shown.
- **Automation**: profile and lighting per application (KDE Plasma / KWin).
- **Mouse jiggler**: invisible, circle, zigzag or your own recorded movement; schedule, auto-off, tray menu.
- Statistics (clicks, wheel, distance), switch-bounce (double click) warning, polling-rate/sensor test.
- Backup/restore of all profiles, export/import of single profiles (imported commands and macros must be
  confirmed), command-line tool `razer-manager-cli`.
- Tray icon, autostart, single instance, **German and English UI**, German and US keyboard layouts.

### Security
- Runs as a normal user; one udev rule (`uaccess`) grants access to Razer devices for the logged-in user only.
- Settings, statistics and backups are stored with mode `0600`.
- No network access.
