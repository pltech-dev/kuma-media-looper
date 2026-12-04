#!/bin/bash
# Enable a custom HDMI mode on the Pi (kernel video= option, CVT timings).
#   sudo bash set-resolution.sh 3456x960@60
#   sudo bash set-resolution.sh reset
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
CMD=/boot/firmware/cmdline.txt; [ -f "$CMD" ] || CMD=/boot/cmdline.txt
ARG="$1"
if [ "$ARG" != reset ] && ! [[ "$ARG" =~ ^([0-9]{3,4})x([0-9]{3,4})(@([0-9]+))?$ ]]; then
  echo "Usage: set-resolution.sh WIDTHxHEIGHT[@HZ] | reset"; exit 1
fi
W=${BASH_REMATCH[1]}; H=${BASH_REMATCH[2]}; HZ=${BASH_REMATCH[4]:-60}

PORT=HDMI-A-1   # connected port, default HDMI0
for c in /sys/class/drm/card*-HDMI-A-*; do
  if [ "$(cat $c/status)" = connected ]; then PORT=${c##*/card?-}; break; fi
done

cp "$CMD" "$CMD.looper-backup"
sed -i -E '1 s/ video=HDMI-A-[0-9]:[0-9]+x[0-9]+MR?@[0-9]+D?//g' "$CMD"
if [ "$ARG" != reset ]; then
  F=M; [ "$HZ" = 60 ] && F=MR    # reduced blanking is defined for 60 Hz
  sed -i "1 s/\$/ video=$PORT:${W}x${H}${F}@${HZ}D/" "$CMD"
fi
echo "cmdline: $(cat "$CMD")"
echo "Rebooting..."
reboot
