# Razer Manager

**Configure Razer mice on Linux without a kernel module** – so it also works with **Secure Boot**
enabled, where the OpenRazer kernel module cannot be loaded.

[🇩🇪 Deutsche Version](README.de.md)

Tested with the **Razer Basilisk V3** (USB ID `1532:0099`) on Fedora / KDE Plasma (Wayland).
Other Razer mice can be added with the built-in **learning mode**.

> 🤖 **Built with AI assistance:** most of the code was written by an AI assistant (Claude by Anthropic).
> See [AI assistance](#ai-assistance) below.

![Buttons](docs/en/buttons.png)

## Features

| Area | What you can do |
|---|---|
| **Sensitivity** | 1–5 DPI stages (100–26000 DPI, X/Y separately), polling rate 125/500/1000 Hz, live DPI display |
| **Buttons** | remap all 13 buttons in the mouse itself: mouse buttons (incl. turbo), keyboard keys and combinations (record by pressing), media keys, DPI up/down/cycle, sniper with its own DPI, scroll mode, profile switch, disable |
| **PC actions & macros** | a button starts a program or command, takes a screenshot, locks the screen, triggers KDE window actions (overview, switch desktop …) or types a macro (text, key combos, pauses). **Short press / long press** = two actions per button |
| **Scroll wheel** | free spin, scroll acceleration, smart reel |
| **Lighting** | scroll wheel, logo, underglow. *Hardware effects* (stored in the mouse): off, static, spectrum, wave (with speed). *Software effects*: breathing, breathing (2 colors), reactive, rainbow wave, starlight, chaser, **music visualizer**, **ambilight** (mouse glows in your screen colors) |
| **DPI colors** | every DPI stage in its own color (underglow flashes / wheel shows the stage), sniper button colors the mouse |
| **Notifications** | the mouse blinks on new desktop notifications, optionally only for certain programs |
| **Onboard profiles** | choose which of the 5 profiles the profile button cycles through; switches are detected and shown |
| **Automation** | profile and lighting per application – e.g. a game gets its own DPI, buttons and color (KDE Plasma) |
| **Mouse jiggler** | keeps the PC awake: invisible, circle, zigzag or **your own recorded movement**, every X seconds, auto-off, tray menu; stops as soon as you move the real mouse |
| **Statistics & diagnostics** | clicks, wheel, distance; warning for bouncing switches (unwanted double clicks); polling rate and sensor test |
| **More** | tray icon, autostart, on-screen display (KDE OSD), lights off while locked, backup/restore, export/import single profiles, learning mode for other mice, command-line tool, **English and German UI**, German and US keyboard layouts |

Buttons, DPI stages and hardware effects are **stored in the mouse** and keep working without this program
(also on Windows). Software effects, PC actions, macros, automation, jiggler and on-screen display need the
running program (tray / autostart).

| | |
|---|---|
| ![DPI](docs/en/dpi.png) | ![Lighting](docs/en/lighting.png) |
| ![Automation](docs/en/automation.png) | ![Jiggler](docs/en/jiggler.png) |

## Installation

Requirements: Python ≥ 3.10 and PyQt6 (`sudo dnf install python3-pyqt6` or `sudo apt install python3-pyqt6`).
Optional: `numpy` + PipeWire (`pw-record`) for the music visualizer, GStreamer with `pipewiresrc` and
PyGObject for ambilight. Window detection (automation) requires KDE Plasma.

```bash
git clone https://github.com/1klausimausi1/razer-manager.git
cd razer-manager
./install.sh
```

The script installs to `~/.local/share/razer-manager`, adds a menu entry and the commands `razer-manager`
and `razer-manager-cli`, and installs (once, with `sudo`) the udev rule
`/etc/udev/rules.d/70-razer-manager.rules` so that the logged-in user may access Razer mice.
Uninstall: `./install.sh --remove`

Alternatively with pipx (then install the udev rule yourself):

```bash
pipx install .
sudo install -m 644 70-razer-manager.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules
```

## Command line

```bash
razer-manager-cli info                         # overview
razer-manager-cli stages 400,800,1600 --active 2
razer-manager-cli dpi 1200
razer-manager-cli poll 1000
razer-manager-cli backup ~/mouse.json
razer-manager-cli restore ~/mouse.json
razer-manager-cli -p 2 factory-buttons         # profile 2: all buttons to factory defaults
```

## How it works

Razer mice accept commands as 90-byte HID feature reports; on the Basilisk V3 through vendor interface 3.
Razer Manager talks to it directly via `/dev/hidraw` – no kernel module.

- Button mapping: command class `0x02`, `0x0C` set / `0x8C` get, arguments
  `[profile, button, layer, type, length, params…]`. Profile `0` is the live slot, `1–5` are onboard profiles.
- DPI stages `0x04/0x06`, effects `0x0F/0x02`, per-LED frames `0x0F/0x03` (software effects).
  Basilisk V3 LEDs: 0 = logo, 1 = wheel, 2–12 = underglow (starting front left).
- Onboard profiles: `0x05/0x81` lists enabled profiles, `0x05/0x02 [n]` enables, `0x05/0x03 [n]` disables a
  profile. A profile switch via the button is reported as a DPI report followed directly by a scroll report.
- PC actions: the button gets a free key combination (F14–F19, also with Shift/Ctrl/Alt) in the firmware; the
  program detects it on the mouse's keyboard interface. F13 and F20–F23 are used by KDE and avoided.
- Macros and the jiggler use a virtual keyboard/mouse (`/dev/uinput`).
- Ambilight uses the ScreenCast portal (KDE asks for permission) and GStreamer/PipeWire, scaled to 32×18 pixels.
- A lock (`flock`) prevents several programs from talking to the mouse at once (it has a single answer buffer).

## Known limitations

- Only tested with the Basilisk V3. Use the **learning mode** (Settings tab) for other models; the description
  is saved to `~/.config/razer-manager/models/` – please submit it as an issue so others benefit.
- Breathing/reactive are not available as hardware effects on the Basilisk V3, hence software effects.
- No command to directly switch the active onboard profile was found; automation copies the wanted profile
  into the live slot instead (stored profiles stay unchanged).
- Hypershift (second button layer): the layer is writable, but the code for the trigger button is unknown.
  Use “short press / long press” instead.
- Automation and window detection use a KWin script and therefore require **KDE Plasma**.
- Games with Razer Chroma effects do not control the mouse on Linux (the required Razer service is missing).

## Security & privacy

- Runs entirely as a normal user; `sudo` is only needed once for the udev rule (`uaccess` = logged-in user only).
- No network access. Settings, statistics and backups live in `~/.config/razer-manager/` with mode `0600`.
- Commands and macros in imported profiles are shown and must be confirmed (default: import without them).
- Notifications: only program name and summary are read, nothing is stored. Ambilight only sees a 32×18 pixel
  image, nothing is stored. The jiggler only looks at the Razer mouse, the keyboard is never read.
- While the jiggler runs the PC does not lock itself – it has an auto-off and pauses while the screen is locked.
- The original state of the mouse is backed up on first start (`~/.config/razer-manager/backups/`).

## Contributing

Bug reports, translations and device descriptions for other Razer mice (learning mode → JSON) are welcome.

## AI assistance

This project was developed in an AI-assisted way: **most of the code was written by Claude (Anthropic)**,
including reverse-engineering the mouse protocol from experiments on the device. The maintainer directed the
development, decided on the features and tested them on a real Razer Basilisk V3.

What that means for you:
- Features were tested on one mouse model (Basilisk V3) on Fedora / KDE Plasma – other setups are untested.
- The device protocol is undocumented and was worked out by trial and error; the program backs up the
  original state of the mouse on first start (`~/.config/razer-manager/backups/`).
- Reviews, bug reports and improvements are very welcome – especially from people who know the Razer protocol.

## License

GPL-3.0-or-later, see [LICENSE](LICENSE).

This project is not affiliated with Razer Inc. “Razer” and “Basilisk” are trademarks of Razer Inc.
