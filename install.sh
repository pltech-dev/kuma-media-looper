#!/bin/bash
# Run on the Pi (Raspberry Pi OS Bookworm/Trixie, Lite is fine):  bash install.sh
# Needs a Raspberry Pi 4 or newer with at least 2 GB RAM.
set -e

# ---- hardware check (before anything is installed) ----
MODEL="$(tr -d '\0' 2>/dev/null </proc/device-tree/model || true)"
MEM_KB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || true)"
fail() { echo "Cannot install: $1" >&2; echo "Kuma Media Looper needs a Raspberry Pi 4 or newer with at least 2 GB RAM." >&2; exit 1; }
[[ "$MODEL" =~ ^Raspberry\ Pi\ (Compute\ Module\ )?[4-9] ]] || fail "unsupported board: ${MODEL:-unknown}"
[ "${MEM_KB:-0}" -ge 1700000 ] || fail "not enough memory: $(( ${MEM_KB:-0} / 1024 )) MB"   # a 2 GB board reports about 1.8 GB
echo "Hardware OK: $MODEL, $(( MEM_KB / 1024 )) MB RAM"
# ---- end of hardware check ----

DIR="$(cd "$(dirname "$0")" && pwd)"
sudo apt-get update
sudo apt-get install -y --no-install-recommends mpv ffmpeg python3-venv
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -r "$DIR/requirements.txt"
sed -e "s|__USER__|$USER|g" -e "s|__DIR__|$DIR|g" "$DIR/looper.service" | sudo tee /etc/systemd/system/looper.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now looper
sudo bash "$DIR/usb-setup.sh"
sudo bash "$DIR/ap-setup.sh" || echo "Access point fallback was not installed."
[ "$SPLASH" = 0 ] || sudo bash "$DIR/splash-setup.sh" || echo "Boot splash was not installed."
echo "Done: http://$(hostname -I | awk '{print $1}')   OSC: UDP 9000"
