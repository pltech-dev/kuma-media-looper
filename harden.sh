#!/bin/bash
# Slim down Raspberry Pi OS Lite for a dedicated looper: faster boot, quiet screen, fewer services.
# Run once after install.sh:  bash harden.sh   (then reboot)
set -e
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot   # Bookworm+ uses /boot/firmware

# Services a looper never needs (ignore ones that do not exist)
for s in bluetooth hciuart triggerhappy ModemManager cups avahi-daemon \
         apt-daily.timer apt-daily-upgrade.timer man-db.timer \
         userconfig keyboard-setup; do
  sudo systemctl disable --now "$s" 2>/dev/null || true
done

# Quiet boot, no logo, no cursor, no screen blanking
if ! grep -q "logo.nologo" $BOOT/cmdline.txt; then
  sudo sed -i '1 s/$/ quiet loglevel=3 logo.nologo vt.global_cursor_default=0 consoleblank=0/' $BOOT/cmdline.txt
fi
grep -q '^disable_splash=1' $BOOT/config.txt || echo 'disable_splash=1' | sudo tee -a $BOOT/config.txt >/dev/null
grep -q '^boot_delay=0'   $BOOT/config.txt || echo 'boot_delay=0'   | sudo tee -a $BOOT/config.txt >/dev/null

# Wi-Fi/Bluetooth radios off if you use Ethernet only: uncomment next line
# echo 'dtoverlay=disable-bt' | sudo tee -a $BOOT/config.txt

echo "Done. Reboot to apply: sudo reboot"
