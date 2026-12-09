#!/bin/bash
# Boot splash screen (logo instead of boot messages) for Kuma Media Looper.  Run once:  sudo bash splash-setup.sh
#   sudo bash splash-setup.sh remove     back to the normal boot messages
# Installs Plymouth with the Kuma Media Looper theme and adds "quiet splash" to the kernel command line
# (a backup is kept next to it as cmdline.txt.looper-bak). The splash stays until the looper takes over the screen.
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
DIR="$(dirname "$(readlink -f "$0")")"
THEME=kuma-media-looper
CMD=/boot/firmware/cmdline.txt
[ -f "$CMD" ] || CMD=/boot/cmdline.txt
[ -f "$CMD" ] || { echo "Cannot find cmdline.txt - splash skipped."; exit 0; }
TOKENS="quiet splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0"

if [ "$1" = remove ]; then
    line="$(tr -d '\n' < "$CMD")"
    for t in $TOKENS; do line="${line// $t/}"; done
    line="${line//console=tty3/console=tty1}"
    printf '%s\n' "$line" > "$CMD"
    rm -f /etc/systemd/system/looper.service.d/splash.conf
    command -v plymouth-set-default-theme >/dev/null && plymouth-set-default-theme --reset -R >/dev/null 2>&1 || true
    rm -rf "/usr/share/plymouth/themes/$THEME"
    systemctl daemon-reload
    echo "Boot splash removed. Reboot to see the normal boot messages."
    exit 0
fi

[ -f "$DIR/splash/logo.png" ] || { echo "splash/logo.png is missing."; exit 1; }
if ! grep -qs '^auto_initramfs=1' /boot/firmware/config.txt /boot/config.txt && ! ls /boot/firmware/initramfs* >/dev/null 2>&1; then
    echo "This system does not use an initramfs, the splash cannot be installed."
    exit 0
fi

apt-get update -qq
apt-get install -y --no-install-recommends plymouth

mkdir -p "/usr/share/plymouth/themes/$THEME"
install -m 644 "$DIR"/splash/logo.png "$DIR"/splash/$THEME.plymouth "$DIR"/splash/$THEME.script "/usr/share/plymouth/themes/$THEME/"
plymouth-set-default-theme -R "$THEME"                       # also rebuilds the initramfs

cp -n "$CMD" "$CMD.looper-bak"
line="$(tr -d '\n' < "$CMD")"
line="${line//console=tty1/console=tty3}"                    # boot messages go to an unused console
for t in $TOKENS; do [[ " $line " == *" $t "* ]] || line="$line $t"; done
printf '%s\n' "$line" > "$CMD"

# let the splash end just before the looper takes over the screen (mpv needs the display to itself)
if [ -f /etc/systemd/system/looper.service ]; then
    mkdir -p /etc/systemd/system/looper.service.d
    printf '[Unit]\nAfter=plymouth-start.service\n[Service]\nExecStartPre=-/usr/bin/plymouth quit --retain-splash\n' > /etc/systemd/system/looper.service.d/splash.conf
fi
systemctl daemon-reload
echo "Boot splash installed. Reboot to see it:  sudo reboot"
echo "Undo: sudo bash splash-setup.sh remove   (backup of the old command line: $CMD.looper-bak)"
