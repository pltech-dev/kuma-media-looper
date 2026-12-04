#!/bin/bash
# Auto-mount USB drives read-only under /media/usb/<label> for Pi Looper.  Run once:  sudo bash usb-setup.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }

cat > /usr/local/bin/looper-usb-mount <<'SH'
#!/bin/sh
# called by udev with the partition name (e.g. sda1); ID_FS_LABEL comes from udev
dev="/dev/$1"
findmnt -S "$dev" >/dev/null 2>&1 && exit 0          # already mounted (e.g. the system disk)
name=$(printf %s "$ID_FS_LABEL" | tr -c 'A-Za-z0-9_-' '_')
[ -n "$name" ] || name="$1"
mountpoint -q "/media/usb/$name" && name="${name}_$1"
exec systemd-mount --no-block --collect -o ro,nosuid,nodev,noexec "$dev" "/media/usb/$name"
SH
chmod 755 /usr/local/bin/looper-usb-mount

cat > /usr/local/bin/looper-usb-umount <<'SH'
#!/bin/sh
# unmounts the mount points of a pulled drive, even if a file on it is still open
awk -v d="/dev/$1" '$1==d && index($2,"/media/usb/")==1 {print $2}' /proc/mounts | while read -r t; do
    systemd-run --no-block --collect umount -l "$t"     # udev itself cannot unmount
done
SH
chmod 755 /usr/local/bin/looper-usb-umount

# clean up mounts left behind by drives that are already gone
awk 'index($2,"/media/usb/")==1 {print $1, $2}' /proc/mounts | while read -r d t; do
    [ -b "$d" ] && [ -e "/sys/class/block/${d#/dev/}" ] || umount -l "$t"
done

cat > /etc/udev/rules.d/99-looper-usb.rules <<'RULE'
ACTION=="add", SUBSYSTEM=="block", ENV{ID_BUS}=="usb", ENV{ID_FS_USAGE}=="filesystem", RUN+="/usr/local/bin/looper-usb-mount %k"
ACTION=="remove", SUBSYSTEM=="block", KERNEL=="sd*", RUN+="/usr/local/bin/looper-usb-umount %k"
RULE

mkdir -p /media/usb
udevadm control --reload
udevadm trigger --action=add --subsystem-match=block --property-match=ID_BUS=usb   # drives already plugged in
echo "USB auto-mount ready. Plug in a drive."
