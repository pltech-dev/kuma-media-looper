# Kuma Media Looper

Video and image looper for Raspberry Pi with a web UI and OSC control. Runs on Raspberry Pi OS Lite using mpv,
no desktop needed.

## Features

- Loops video and images; groups (folders) with their own playlists and drag-to-reorder
- Automatic USB mode: plug in a drive and it plays
- Real crossfade slideshows from images on a USB drive
- IN / OUT trim, fade through black, 90° rotation, scaling modes
- Screen resolution selection, including custom LED wall sizes such as 3456x960
- Uploads through the browser with automatic conversion
- Player status: screen mode, source, frame rate, decoding, dropped frames, CPU temperature
- OSC control with optional feedback
- Found automatically on the local network (mDNS / Bonjour)
- Own Wi-Fi access point, so it works without any network; join an existing Wi-Fi from the panel

The complete list of what it does today is in [FEATURES.md](FEATURES.md).

## Requirements

Raspberry Pi **4 or newer with at least 2 GB RAM** (Pi 4, 400, CM4, 5); the installer refuses anything smaller.
Tested on a Pi 4 Model B 2 GB with Raspberry Pi OS Lite (trixie). Pi 5 is accepted by the installer but untested.

## Install

One line on the Pi (Raspberry Pi OS Lite 64-bit, Pi 4 or newer, internet needed), then reboot:

```bash
mkdir -p ~/pi-looper && curl -fsSL https://codeload.github.com/pltech-dev/kuma-media-looper/tar.gz/refs/heads/main | tar xz --strip-components=1 -C ~/pi-looper && bash ~/pi-looper/install.sh
```

Full step-by-step guide: [Install manual](#install-manual).

## Install manual

### What you need
- Raspberry Pi 4, 400, CM4 or 5 with at least 2 GB RAM (a case with a fan is recommended)
- microSD card (16 GB or more, good quality) and a power supply for your model
- A screen or LED processor on the HDMI port (micro HDMI port 0 on a Pi 4, the one next to USB-C)
- A computer for flashing the card; internet on the Pi during the installation (Ethernet or Wi-Fi)

### 1. Flash the card
1. In **Raspberry Pi Imager** choose your Pi, then **Raspberry Pi OS Lite (64-bit)**.
2. Open the OS settings and set: a hostname (e.g. `mediaplayer`), a user name and password, **enable SSH**, your Wi-Fi
   name, password and **Wi-Fi country**, and the time zone.
3. Write the card, put it in the Pi, connect the screen, power on. The first boot takes a minute or two.

### 2. Log in over SSH
From a Mac or Linux terminal (Windows: PowerShell):

```bash
ssh <user>@<hostname>.local
```

If the name is not found, use the Pi's address from your router instead.

### 3. Install
Run the one-liner on the Pi. It downloads the player, installs the packages, the service, USB auto-mount, the Wi-Fi
access point and the boot splash. It asks for your password (`sudo`) and takes a few minutes.

```bash
mkdir -p ~/pi-looper && curl -fsSL https://codeload.github.com/pltech-dev/kuma-media-looper/tar.gz/refs/heads/main | tar xz --strip-components=1 -C ~/pi-looper && bash ~/pi-looper/install.sh
```

The installer first checks the board (Pi 4 or newer, 2 GB or more) and stops with a message if it does not fit.
Options (put them before `bash`): `SPLASH=0` skips the boot splash. Without internet on the Pi, copy this folder over
and run `bash install.sh` in it (the packages still need to be downloaded).
If you are connected over Wi-Fi, the Pi stays on it; the access point starts when you switch to it in the panel.

### 4. Reboot and open the panel
```bash
sudo reboot
```

After about 25 seconds the logo disappears and the player is running. Open the panel in a browser:

- `http://kumalooper-<hostname>.local` or `http://<pi-address>` on the same network
- or join the Pi's own Wi-Fi `KumaMediaLooper-<hostname>` (password `12345678`) and open `http://192.168.4.1`

### 5. First steps
1. **Upload** a video or image (or plug in a USB drive with files: it plays at once).
2. Settings → **Output**: pick the screen resolution. For an LED wall with a custom size see *Resolution and scaling*.
3. Settings → **Network**: join your Wi-Fi if you want the Pi on your network; change the access point password
   (see *Wi-Fi access point*), because the default is public knowledge.
4. Put the group you want to start automatically in slot 1 (the first tab). It starts by itself after every power-up.

### Optional: harden
```bash
bash ~/pi-looper/harden.sh && sudo reboot
```
Quiet boot and unneeded services off.

### Update
Run the same one-liner again, then `sudo systemctl restart looper`. Your media, groups and settings stay
(`media/` and `config.json` are not touched). To pick up changes to the access point or the splash, run
`bash ~/pi-looper/install.sh` once more and reboot.

### Uninstall
```bash
sudo bash ~/pi-looper/ap-setup.sh remove       # access point
sudo bash ~/pi-looper/splash-setup.sh remove   # boot splash
sudo bash ~/pi-looper/set-resolution.sh reset  # custom resolution, if you set one
sudo systemctl disable --now looper
```
Then delete `~/pi-looper` if you no longer need the media in it.

### Troubleshooting
| Problem | What to do |
|---|---|
| "Cannot install: unsupported board" | Needs a Pi 4 or newer with 2 GB RAM or more |
| Panel does not open | `systemctl status looper`, `journalctl -u looper -f`; try `http://<address>:8080` |
| `.local` name not found | Use the IP address; on Windows install Bonjour or use the address |
| No picture | Check the HDMI port, try another cable or resolution (Output → Auto); see `journalctl -u looper` |
| Nothing plays after power-up | Put a group in slot 1; make sure it has files; check Output → *After reboot* |
| Video stutters | Panel Status → Decoding: *software* means the CPU is decoding; convert to H.264 or H.265 |
| Locked out of the network | The access point comes back by itself after 45 s without the network; join it and fix the Wi-Fi |
| Pi gets hot (80 °C+) | Add a case with a fan; the Pi slows down by itself above 80 °C |

> The web UI and OSC have **no authentication**. Use it only on a trusted network.

Power cuts: uploaded media sits on the SD card, so use a good card, or keep media on a USB drive.

## Discovery (mDNS / Bonjour)

The looper announces itself on the local network as `Kuma Media Looper (<hostname>)` with the services
`_kumamedialooper._tcp` (web UI, TXT record `osc` = OSC port), `_http._tcp` and `_osc._udp`.
On a Mac: `dns-sd -B _kumamedialooper._tcp`. Disable with `"mdns": false` in `config.json`.

## Small touch panel (preview)

`panel.py` is a 480x320 control panel for 3.5" touch screens: transport, files, groups and status. It talks to the
looper's HTTP API. For now it runs as a browser preview; screen and touch drivers are not included yet.

```
venv/bin/python panel.py --preview 8081            # open http://<pi-address>:8081
venv/bin/python panel.py --preview 8081 --demo     # made-up data
```

## Wi-Fi access point

The Pi broadcasts its own Wi-Fi network and the panel is reachable there, with or without an Ethernet cable:

- network name `KumaMediaLooper-<hostname>`, password `12345678`
- panel `http://192.168.4.1` (the Pi is also `ssh pi@192.168.4.1`)

The access point **stays on** (also with a cable plugged in) until you choose a Wi-Fi network: panel → **Network** box →
type or pick the network (Scan), enter the password, Connect. The access point then switches off and the Pi stays on
that network (reach it at `http://kumalooper-<hostname>.local`). If that network is lost for 45 s the access point
comes back, so you can never get locked out; while nobody is connected to it the Pi looks for the network again every
3 minutes. **Use access point instead** goes back to the permanent access point.

Clients of the access point get an address from the Pi but no internet, and the Pi does not route their traffic into
your other networks. Scanning for networks while the access point is on can return a short or old list; just type the name.

Installed by `install.sh`. If the Pi is on Wi-Fi at that moment it stays on it (so an installation over Wi-Fi is not cut);
switch to the access point in the panel, or run `sudo AP_MODE=ap bash ap-setup.sh`. Change the name or password with
`sudo AP_SSID=MyName AP_PASS=secret123 bash ap-setup.sh`; remove with `sudo bash ap-setup.sh remove`.
Needs NetworkManager (Raspberry Pi OS Bookworm or newer) and the Wi-Fi country set. Log: `journalctl -u looper-ap -f`.
The default password is short on purpose and the panel has no login: anyone who joins can control the looper and
change its network settings.

## Boot splash

The Pi shows the Kuma Media Looper logo while it boots instead of the Linux boot messages. `install.sh` sets it up
(skip with `SPLASH=0`); on its own: `sudo bash splash-setup.sh`, then reboot. It uses Plymouth, adds `quiet splash` to
`cmdline.txt` (backup: `cmdline.txt.looper-bak`), moves the boot messages to an unused console and switches the
login prompt on the HDMI screen off (it would flash when the player restarts; use SSH). Undo with
`sudo bash splash-setup.sh remove`. Replace `splash/logo.png` to use your own logo (run the script again).

## Media and groups

Every sub-folder of `media/` is a **group**; loose files in `media/` form the main group. Create and delete groups in
the web UI or make folders over SSH. Drag rows or use ▲▼ to reorder; the order is saved per group. A lone image stays
on screen; with several files each image shows for **Image time** seconds.

After a reboot the group in slot 1 (the first tab) starts by itself, video or images alike, with no prompt.
Settings → Output → **After reboot** switches this to *Last used* (config key `boot_group`: `first` or `last`).

## Upload conversion

Uploaded video that is not already playable in hardware is re-encoded on the Pi in the background and joins the loop
when done. Conversion on the Pi takes a while, so convert long files on a computer first. Tune or disable with
`convert`, `target_width`, `target_height`, `target_fps` and `target_bitrate` in `config.json`.

**Decoders:** the Pi 4 decodes H.264 (8-bit 4:2:0, up to 1080p60), H.265 (up to 4K60, 8/10-bit 4:2:0) and MJPEG in
hardware; the Pi 5 only H.265 (its CPU is about twice as fast, so 1080p60 H.264 is fine in software). Everything else
uses the CPU. Measured on a Pi 4 at 1080p25: ProRes Proxy 1.5x real time, LT 1.2x, 422 1.0x, HQ 0.9x, 4444 0.4x, DNxHR HQ
1.5x, HAP 1.6x, VP9 1.1x, AV1 0.6x (the Pi 5 figures are an estimate, about 2x). The file list marks files that need the
CPU ("CPU decode", amber) or are too heavy for it ("too heavy for the CPU", red). **ProRes** the CPU can decode in real
time is kept as uploaded, nothing is converted (Pi 4: Proxy and LT at 1080p25; Pi 5, estimated: also Proxy and LT at
1080p50); heavier ProRes is converted like any other format. For wide canvases (e.g. 3456x960) and 50/60 fps use H.265
(all-intra if you want frame-exact loops): it is decoded by the hardware on both boards.
Keep the Pi cool (a case with a fan): it slows down from 80 C.

## USB drives

A plugged-in drive (FAT32 / exFAT / NTFS / ext4) is mounted **read-only** and shows up as a "USB" group (plus one
group per folder). The looper switches to it on insert and back on removal (`"usb_autoplay": false` to disable).

- One video or image loops / stays on screen; several videos loop as a playlist.
- Several images become a slideshow with a real cross-dissolve (default 10 s per image, 0.5 s crossfade). The Pi first
  renders it into a video (cached in `cache/slides/`) and holds the first image until that is ready.
- **Output → USB drive**: *Match files* switches the screen to the size of the first file (or the nearest mode with
  the same shape) if the screen offers it; *Keep mine* always uses your resolution.

Files on USB are not converted, so they must be playable as they are (H.264 up to 1080p, or HEVC).
USB support can be reinstalled on its own with `sudo bash ~/pi-looper/usb-setup.sh`.

## Resolution and scaling

Modes reported by the screen apply immediately. A **custom resolution** (e.g. an LED wall) needs a kernel setting,
once, with sudo (the Pi reboots):

```
sudo bash ~/pi-looper/set-resolution.sh 3456x960@50
sudo bash ~/pi-looper/set-resolution.sh reset     # undo
```

The screen or LED processor must accept that timing (CVT reduced blanking).

Content wider than 1920 px should be **H.265/HEVC** (the Pi 4 hardware limit for H.264 is 1920x1080):

```
ffmpeg -i in.mp4 -vf scale=3456:960,fps=50 -c:v libx265 -b:v 20M -pix_fmt yuv420p -tag:v hvc1 out.mp4
```

**Direct H.265** sends HEVC frames straight to a hardware video plane: measured 0 dropped frames at 3456x960@50 on a
Pi 4 (about 3 drops/s without it). Rotation and fade are not expected to apply to H.265 video in this mode.

Scaling: **Fit** (whole picture), **Fill H** / **Fill V** (fill width / height, keep proportions),
**Fill H+V** (stretch), **Crop** (cover), **1:1** (original pixels).

## Trim, rotation, fade

- Drag the two triangles under the progress bar to set IN / OUT for a video (double-click resets).
- Rotation in 90° steps for video and images, remembered across restarts.
- **Fade black** dips through black between items and on manual changes (0 = hard cut).

## OSC (UDP 9000)

| Address | Meaning |
|---|---|
| `/play`, `/play 2`, `/play file.mp4` | resume, play by index (from 0) or name |
| `/pause [0\|1]`, `/toggle`, `/stop`, `/restart` | transport |
| `/next`, `/prev`, `/seek <sec>` | navigation |
| `/in <sec>`, `/out <sec>`, `/trim` | trim; `/trim` resets |
| `/group <index\|name\|usb>` | switch group (`root` = main) |
| `/mode all\|one` | loop mode |
| `/rotate [0\|90\|180\|270]` | next step or exact angle |
| `/scaling fit\|fillh\|fillv\|stretch\|fill\|native` | scaling |
| `/resolution auto\|WxH@Hz` | screen mode |
| `/usbres 1\|0` | match USB files / keep own resolution |
| `/direct 0\|1` | Direct H.265 |
| `/imagetime <sec>`, `/crossfade <sec>`, `/fade <sec>` | timing |
| `/volume 0-130`, `/reload` | |

Optional feedback: set `"osc_feedback": ["192.168.1.50", 9001]` in `config.json` to receive
`/status/current|playing|volume|mode`.

## Configuration and logs

`config.json` is created on the first setting change; defaults are in `looper.py` (`audio_device`, `mpv_args`,
`web_port`, `osc_port`, ...). Logs: `journalctl -u looper -f`. Restart: `sudo systemctl restart looper`.
