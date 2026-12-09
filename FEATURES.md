# Kuma Media Looper: what it does today

Video and image looper for Raspberry Pi 4 or newer (Pi 5 accepted, untested), running on Raspberry Pi OS Lite with mpv
on the screen directly (no desktop). Everything is controlled from a web panel or over OSC.

## Playback
- Loops video and still images; one file loops, several play as a playlist (loop all / loop one)
- Hardware decoding of H.264 (Pi 4) and H.265 (Pi 4 and 5); other codecs fall back to the CPU
- Transport: play, pause, stop, next, previous, seek, restart, volume
- IN / OUT trim per file (drag the markers under the progress bar, double-click resets)
- Fade through black between items and on manual changes (0 = hard cut)
- 90° rotation steps (portrait walls), remembered across restarts
- Scaling: Fit, Fill H, Fill V, Fill H+V (stretch), Crop, 1:1
- Direct H.265 mode: HEVC frames straight to a hardware plane, 0 dropped frames at 3456x960@50 on a Pi 4
- Still images stay on screen (single image) or rotate with a set time per image (several)
- Black screen at all times: no terminal or login prompt shows on the HDMI output, also when the player restarts

## Media and groups
- Groups = folders; the main group holds loose files
- Create, rename, delete groups (buttons or right-click on the tab)
- Reorder groups and files by dragging or with the arrow buttons; order is saved
- Upload from the browser, with progress
- Automatic conversion of uploads that the Pi cannot play in hardware (H.264 up to 1080p60), in the background
- ProRes the Pi's CPU can decode in real time is kept as uploaded (Pi 4: Proxy and LT at 1080p25)
- Per-file decoder note in the list: hardware, "CPU decode" or "too heavy for the CPU"
- Player status: screen mode, source size, frame rate, decoder (hardware / software), dropped frames, CPU temperature

## Startup
- After a reboot the group in slot 1 starts by itself, video or images, no prompt
- Option "After reboot": slot 1 (default) or the last used group
- A USB drive in the Pi at power-on starts instead of slot 1
- Boot guard: for the first minute the player is restarted if nothing is playing yet
- Boot splash with the Kuma logo (Plymouth); replaceable logo
- Shortened boot: the service starts before the network is up

## USB drives
- Plug in a drive (FAT32, exFAT, NTFS, ext4): it is mounted read-only and plays at once; removing it returns to the previous group
- Each folder on the drive becomes a group of its own
- Several images on a drive become a slideshow with a real cross-dissolve (rendered once, cached)
- Option to match the screen mode to the files on the drive, or keep your resolution

## Screen and resolution
- Any mode the screen reports, applied instantly
- Custom resolutions for LED walls (e.g. 3456x960@50), set with `set-resolution.sh`
- Resolution checker in the panel: green ✓ when the Pi's HDMI can carry the mode (pixel clock limit 600 MHz), red ✕ when not
- Output follows the display: nothing is started on an unplugged screen

## Network
- Own Wi-Fi access point, always on until you pick a Wi-Fi network, so the panel is reachable with no network
- Join an existing Wi-Fi from the panel (scan list, works on iPhone); falls back to the access point if the network is lost
- Ethernet and Wi-Fi addresses shown separately; DHCP or manual IP (address, gateway, DNS) per interface
- Panel on port 80 (port 8080 as a fallback)
- Found on the network by name (mDNS / Bonjour): `kumalooper-<hostname>.local`, plus service records for other Kuma apps
- Reboot button in Settings

## Control
- Web panel in a terminal-style dark theme; works on phone, tablet and desktop; seven-segment timecode
- Collapsible Settings card with sections: Picture, Output, Network, System
- OSC over UDP 9000 for all transport, groups, scaling, rotation, resolution, trim, timing and volume, with optional status feedback
- HTTP API behind the panel (used by the preview touch panel in `panel.py`)

## Installation
- One-line install on a fresh Raspberry Pi OS Lite (see README)
- Installer checks the board (Pi 4 or newer, 2 GB or more) before changing anything
- Optional hardening script (quiet boot, unneeded services off)
- Uninstall options for the access point and the splash

## Known limits
- The web panel and OSC have no login; use only on a trusted network (the access point password is `12345678` by default)
- Uploads are converted on the Pi, which is slow for long files: convert on a computer first
- Files on USB are not converted and must play as they are
- H.264 above 1920x1080 is not decoded in hardware on a Pi 4: use H.265
- ProRes and other CPU-decoded formats depend on the board's speed; Pi 5 figures are estimates, not measurements
- The Pi 4 slows down from 80 °C: use a case with a fan
- The 480x320 touch panel (`panel.py`) is a browser preview only; no screen drivers yet
