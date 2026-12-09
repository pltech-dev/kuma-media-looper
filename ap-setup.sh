#!/bin/bash
# Wi-Fi access point for Kuma Media Looper.  Run once:  sudo bash ap-setup.sh
#   sudo AP_MODE=ap bash ap-setup.sh                           force the access point (leaves the current Wi-Fi)
#   sudo AP_SSID=MyName AP_PASS=secret123 bash ap-setup.sh     change the network name / password
#   sudo bash ap-setup.sh remove                               undo everything
# The Pi broadcasts its own network (default password 12345678) and serves the web panel at http://192.168.4.1
# It stays on, also with an Ethernet cable plugged in, until you choose a Wi-Fi network in the panel (Network box).
# Then the access point switches off and the Pi stays on that network. If that network is lost the access point
# comes back, so you can never get locked out. Needs NetworkManager (Raspberry Pi OS Bookworm or newer).
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }

if [ "$1" = remove ]; then
    systemctl disable --now looper-ap 2>/dev/null || true
    nmcli connection delete looper-ap 2>/dev/null || true
    nmcli connection delete looper-wifi 2>/dev/null || true
    nmcli connection delete looper-eth 2>/dev/null || true
    rm -rf /etc/systemd/system/looper.service.d/port80.conf /etc/systemd/system/looper-ap.service /usr/local/bin/looper-ap /usr/local/bin/looper-wifi \
           /etc/sudoers.d/looper-wifi /var/lib/looper-ap /run/looper-ap.state
    systemctl daemon-reload
    echo "Access point removed."
    exit 0
fi

if ! command -v nmcli >/dev/null || ! systemctl is-active -q NetworkManager; then
    echo "NetworkManager is not running - access point skipped (needs Raspberry Pi OS Bookworm or newer)."
    exit 0
fi

DEV="${AP_DEV:-$(nmcli -g DEVICE,TYPE device | awk -F: '$2=="wifi"{print $1; exit}')}"
[ -n "$DEV" ] || { echo "No Wi-Fi device found - access point skipped."; exit 0; }
SSID="${AP_SSID:-KumaMediaLooper-$(hostname | cut -c1-15)}"
PASS="${AP_PASS:-12345678}"
ADDR="${AP_ADDR:-192.168.4.1/24}"                        # must not clash with the Ethernet / home network
USER_NAME="${SUDO_USER:-$(stat -c %U "$(dirname "$(readlink -f "$0")")")}"
[ "${#PASS}" -ge 8 ] && [ "${#PASS}" -le 63 ] || { echo "The password must have 8 to 63 characters."; exit 1; }
[[ "$ADDR" =~ ^[0-9.]+/24$ ]] || { echo "AP_ADDR must look like 192.168.4.1/24"; exit 1; }
id "$USER_NAME" >/dev/null 2>&1 || { echo "Unknown user $USER_NAME"; exit 1; }

apt-get update -qq
apt-get install -y --no-install-recommends dnsmasq-base iw    # DHCP for the clients that join; signal tools
if ! iw reg get | grep -q '^country [A-Z][A-Z]'; then
    echo "Warning: the Wi-Fi country is not set, the access point may not start: sudo raspi-config nonint do_wifi_country GB"
fi

# Which mode to start in? Never cut the Wi-Fi the installer may be running over, unless asked to.
mkdir -p /var/lib/looper-ap
if [ -n "$AP_MODE" ]; then
    MODE="$AP_MODE"
elif [ -s /var/lib/looper-ap/mode ]; then
    MODE="$(cat /var/lib/looper-ap/mode)"                 # running the script again keeps the choice
elif [[ "$(nmcli -g GENERAL.STATE,GENERAL.CONNECTION device show "$DEV" | tr '\n' ' ')" == "100 "* ]]; then
    MODE=client
else
    MODE=ap
fi
[ "$MODE" = ap ] || [ "$MODE" = client ] || { echo "AP_MODE must be ap or client"; exit 1; }
echo "$MODE" > /var/lib/looper-ap/mode
chmod 644 /var/lib/looper-ap/mode

cat > /usr/local/bin/looper-ap <<'SH'
#!/bin/bash
# Kuma Media Looper: keeps the Wi-Fi access point running (installed by ap-setup.sh).
#   mode "ap":     the access point is always on.
#   mode "client": the Pi uses a Wi-Fi network; the access point only comes back when that network is lost.
AP=looper-ap
DEV="${DEV:-wlan0}"
GRACE="${GRACE:-45}"        # client mode: seconds without Wi-Fi before the access point comes back
RETRY="${RETRY:-180}"       # client mode, access point without clients: look for the network this often
POLL="${POLL:-5}"
MODEFILE="${MODEFILE:-/var/lib/looper-ap/mode}"
STATE="${STATE:-/run/looper-ap.state}"
PIDFILE="${PIDFILE:-/run/looper-ap-dnsmasq.pid}"
LEASES="${LEASES:-/run/looper-ap.leases}"

log() { echo "looper-ap: $*"; }
now() { date +%s; }
wanted() { [ "$(cat "$MODEFILE" 2>/dev/null)" = client ] && echo client || echo ap; }
state() { nmcli -g GENERAL.STATE device show "$DEV" 2>/dev/null; }
conn() { nmcli -g GENERAL.CONNECTION device show "$DEV" 2>/dev/null; }
ssid_of() { nmcli -g 802-11-wireless.ssid connection show "$1" 2>/dev/null; }
mode() {                                                  # client | ap | down
    if [[ "$(state)" == 100* ]]; then
        [ "$(conn)" = "$AP" ] && echo ap || echo client
    else
        echo down
    fi
}
write_state() {                                           # mode, wanted
    local key="$1/$2" name
    [ "$LAST" = "$key" ] && return
    LAST="$key"
    case "$1" in ap) name="$(ssid_of "$AP")";; client) name="$(ssid_of "$(conn)")";; *) name="";; esac
    printf 'mode=%s\nwanted=%s\nssid=%s\n' "$1" "$2" "$name" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"
    chmod 644 "$STATE"
}
clients() {                                               # stations joined to the access point
    if command -v iw >/dev/null; then
        iw dev "$DEV" station dump 2>/dev/null | grep -c '^Station'
    else
        ip neigh show dev "$DEV" 2>/dev/null | grep -cE 'REACHABLE|DELAY|PROBE'
    fi
}
dhcp_alive() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }
stop_dhcp() { dhcp_alive && kill "$(cat "$PIDFILE")" 2>/dev/null; rm -f "$PIDFILE"; }
start_dhcp() {
    stop_dhcp
    local addr base self i
    addr="$(nmcli -g ipv4.addresses connection show "$AP" 2>/dev/null)"
    self="${addr%/*}"
    base="${self%.*}"
    for i in $(seq 1 20); do                              # wait until the access point has its address
        ip -4 -o addr show dev "$DEV" 2>/dev/null | grep -q " $self/" && break
        sleep 1
    done
    dnsmasq --conf-file=/dev/null --port=0 --interface="$DEV" --bind-interfaces --except-interface=lo \
            --dhcp-range="$base.20,$base.99,255.255.255.0,12h" --dhcp-authoritative \
            --dhcp-leasefile="$LEASES" --pid-file="$PIDFILE" && log "DHCP server running on $DEV"
}
start_ap() {
    nmcli radio wifi on >/dev/null 2>&1
    if nmcli -w 20 connection up "$AP" ifname "$DEV" >/dev/null 2>&1; then
        start_dhcp
        log "access point '$(ssid_of "$AP")' is up"
    else
        log "the access point could not be started"
        return 1
    fi
}
stop_ap() {
    stop_dhcp
    nmcli connection down "$AP" >/dev/null 2>&1
}
known() {                                                 # saved Wi-Fi networks, most recently used first
    local ts u
    nmcli -g UUID,TYPE,TIMESTAMP connection show | awk -F: '$2=="802-11-wireless"{print $3, $1}' | sort -rn |
        while read -r ts u; do
            [ "$(nmcli -g 802-11-wireless.mode connection show uuid "$u" 2>/dev/null)" = infrastructure ] && echo "$u"
        done
}
try_client() {
    local u
    write_state joining client
    stop_ap
    for u in $(known); do
        timeout 40 nmcli -w 30 connection up uuid "$u" ifname "$DEV" >/dev/null 2>&1
        [ "$(mode)" = client ] && return 0
    done
    return 1
}

trap 'stop_ap; rm -f "$STATE"; exit 0' TERM INT
down_since=""
ap_since=""
first=1
while true; do
    m="$(mode)"
    w="$(wanted)"
    write_state "$m" "$w"
    if [ "$w" = ap ]; then
        # the access point is always on, whatever else is connected
        if [ "$m" = ap ]; then
            dhcp_alive || start_dhcp
        else
            start_ap || sleep 15
        fi
    elif [ "$first" = 1 ] && [ "$m" != client ]; then
        # just switched to a Wi-Fi network (or booted in client mode): join it right away
        log "joining a known Wi-Fi network"
        if try_client; then
            log "connected to '$(ssid_of "$(conn)")'"
        else
            log "no known Wi-Fi network available: access point"
            start_ap
        fi
    else
        case "$m" in
        client)
            down_since=""
            ap_since=""
            ;;
        ap)
            down_since=""
            dhcp_alive || start_dhcp
            [ -n "$ap_since" ] || ap_since="$(now)"
            if [ $(( $(now) - ap_since )) -ge "$RETRY" ]; then
                if [ "$(clients)" -eq 0 ]; then
                    log "no clients: looking for the Wi-Fi network"
                    if try_client; then
                        log "connected to '$(ssid_of "$(conn)")'"
                    else
                        start_ap
                    fi
                fi
                ap_since="$(now)"
            fi
            ;;
        *)
            ap_since=""
            [ -n "$down_since" ] || down_since="$(now)"
            if [ $(( $(now) - down_since )) -ge "$GRACE" ]; then
                log "no Wi-Fi connection for ${GRACE}s: access point"
                start_ap
                down_since="$(now)"
            fi
            ;;
        esac
    fi
    first=0
    sleep "$POLL"
done
SH
chmod 755 /usr/local/bin/looper-ap

cat > /usr/local/bin/looper-wifi <<'SH'
#!/bin/bash
# Used by the web panel (through sudo) to choose the Wi-Fi network and to reboot.   looper-wifi scan | join | ap | ip | reboot
#   join reads two lines from stdin: network name, password (empty for an open network)
DEV="${DEV:-wlan0}"
MODEFILE="${MODEFILE:-/var/lib/looper-ap/mode}"
AP=looper-ap
case "$1" in
scan)
    nmcli --escape no -t -f SIGNAL,SECURITY,SSID device wifi list ifname "$DEV" --rescan yes 2>/dev/null |
        awk -F: '{ssid = substr($0, length($1) + length($2) + 3)} ssid != "" && !seen[ssid]++ {printf "%s\t%s\t%s\n", ssid, $1, ($2 == "" ? "open" : "secured")}'
    ;;
join)
    IFS= read -r ssid
    IFS= read -r psk
    [ -n "$ssid" ] && [ "$(printf %s "$ssid" | wc -c)" -le 32 ] || { echo "The network name must have 1 to 32 characters."; exit 1; }
    [[ "$ssid$psk" != *[[:cntrl:]]* ]] || { echo "Invalid characters."; exit 1; }
    if [ -n "$psk" ] && { [ "${#psk}" -lt 8 ] || [ "${#psk}" -gt 63 ]; }; then
        echo "The password must have 8 to 63 characters."
        exit 1
    fi
    nmcli connection delete looper-wifi >/dev/null 2>&1
    sec=()
    [ -n "$psk" ] && sec=(wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$psk")
    nmcli connection add type wifi ifname "$DEV" con-name looper-wifi ssid "$ssid" 802-11-wireless.hidden yes \
        connection.autoconnect yes connection.autoconnect-priority 50 "${sec[@]}" >/dev/null || { echo "Could not save the network."; exit 1; }
    echo client > "$MODEFILE"
    nmcli connection modify "$AP" connection.autoconnect no
    systemctl restart --no-block looper-ap                 # the access point switches off, the Pi joins the network
    echo "ok"
    ;;
ap)
    echo ap > "$MODEFILE"
    nmcli connection modify "$AP" connection.autoconnect yes
    systemctl restart --no-block looper-ap
    echo "ok"
    ;;
ip)                                                        # ip eth|wifi auto  |  ip eth|wifi manual ADDR/PREFIX GATEWAY|- DNS,DNS|-
    kind="$2"; method="$3"; addr="$4"; gw="$5"; dns="$6"
    v4() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] && ! [[ ".$1" =~ \.(25[6-9]|2[6-9][0-9]|[3-9][0-9]{2}) ]]; }
    [ "$method" = auto ] || [ "$method" = manual ] || { echo "Invalid mode."; exit 1; }
    if [ "$method" = manual ]; then
        v4 "${addr%/*}" && [[ "$addr" == */* ]] && [[ "${addr#*/}" =~ ^[0-9]+$ ]] && [ "${addr#*/}" -ge 8 ] && [ "${addr#*/}" -le 30 ] || { echo "Invalid address."; exit 1; }
        [ "$gw" = - ] || v4 "$gw" || { echo "Invalid gateway."; exit 1; }
        if [ "$dns" != - ]; then
            for d in ${dns//,/ }; do v4 "$d" || { echo "Invalid DNS."; exit 1; }; done
        fi
        [ "$gw" = - ] && gw=""; [ "$dns" = - ] && dns=""
    else
        addr=""; gw=""; dns=""
    fi
    case "$kind" in
    eth)
        edev="$(nmcli -g DEVICE,TYPE device | awk -F: '$2=="ethernet"{print $1; exit}')"
        [ -n "$edev" ] || { echo "No Ethernet port."; exit 1; }
        nmcli connection delete looper-eth >/dev/null 2>&1
        if [ "$method" = manual ]; then
            nmcli connection add type ethernet ifname "$edev" con-name looper-eth connection.autoconnect yes connection.autoconnect-priority 90 \
                ipv4.method manual ipv4.addresses "$addr" ipv4.gateway "$gw" ipv4.dns "$dns" ipv6.method auto >/dev/null || { echo "Could not save."; exit 1; }
            (sleep 1; nmcli connection up looper-eth ifname "$edev") >/dev/null 2>&1 &
        else
            (sleep 1; nmcli device connect "$edev") >/dev/null 2>&1 &
        fi
        ;;
    wifi)
        cur="$(nmcli -g GENERAL.CONNECTION device show "$DEV")"
        if [ "$cur" != looper-wifi ]; then                 # copy the Wi-Fi network the Pi is on into our own profile
            [ -n "$cur" ] && [ "$cur" != "--" ] && [ "$cur" != "$AP" ] || { echo "Join a Wi-Fi network first."; exit 1; }
            ssid="$(nmcli -g 802-11-wireless.ssid connection show "$cur")"
            psk="$(nmcli -s -g 802-11-wireless-security.psk connection show "$cur")"
            sec=()
            [ -n "$psk" ] && sec=(wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$psk")
            nmcli connection delete looper-wifi >/dev/null 2>&1
            nmcli connection add type wifi ifname "$DEV" con-name looper-wifi ssid "$ssid" 802-11-wireless.hidden yes \
                connection.autoconnect yes connection.autoconnect-priority 50 "${sec[@]}" >/dev/null || { echo "Could not save."; exit 1; }
        fi
        if [ "$method" = manual ]; then
            nmcli connection modify looper-wifi ipv4.method manual ipv4.addresses "$addr" ipv4.gateway "$gw" ipv4.dns "$dns"
        else
            nmcli connection modify looper-wifi ipv4.method auto ipv4.addresses "" ipv4.gateway "" ipv4.dns ""
        fi
        echo client > "$MODEFILE"
        (sleep 1; nmcli connection up looper-wifi ifname "$DEV") >/dev/null 2>&1 &
        ;;
    *) echo "Invalid interface."; exit 1;;
    esac
    echo "ok"
    ;;
reboot)
    (sleep 2; systemctl reboot) >/dev/null 2>&1 &
    echo "ok"
    ;;
*)
    echo "usage: looper-wifi scan|join|ap|ip|reboot"
    exit 2
    ;;
esac
SH
chmod 755 /usr/local/bin/looper-wifi

echo "$USER_NAME ALL=(root) NOPASSWD: /usr/local/bin/looper-wifi" > /etc/sudoers.d/looper-wifi.tmp
chmod 440 /etc/sudoers.d/looper-wifi.tmp
visudo -cf /etc/sudoers.d/looper-wifi.tmp >/dev/null || { rm -f /etc/sudoers.d/looper-wifi.tmp; echo "sudoers check failed"; exit 1; }
mv /etc/sudoers.d/looper-wifi.tmp /etc/sudoers.d/looper-wifi

cat > /etc/systemd/system/looper-ap.service <<UNIT
[Unit]
Description=Kuma Media Looper Wi-Fi access point
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Environment=DEV=$DEV
ExecStart=/usr/local/bin/looper-ap
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

nmcli connection delete looper-ap >/dev/null 2>&1 || true
[ "$MODE" = ap ] && AUTO=yes || AUTO=no
nmcli connection add type wifi ifname "$DEV" con-name looper-ap autoconnect "$AUTO" connection.autoconnect-priority 100 \
    ssid "$SSID" 802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp \
    ipv4.method manual ipv4.addresses "$ADDR" ipv4.never-default yes ipv6.method disabled >/dev/null

# the web panel on port 80 instead of 8080 (no port number to type)
if [ -f /etc/systemd/system/looper.service ]; then
    sed -i 's/^After=network.target$/After=sysinit.target/' /etc/systemd/system/looper.service   # start without waiting for the network (about 8 s faster)
    mkdir -p /etc/systemd/system/looper.service.d
    printf '[Service]\nEnvironment=LOOPER_WEB_PORT=80\nAmbientCapabilities=CAP_NET_BIND_SERVICE\n' > /etc/systemd/system/looper.service.d/port80.conf
    PORT_CHANGED=1
fi
systemctl daemon-reload
systemctl enable looper-ap >/dev/null 2>&1
systemctl restart looper-ap
[ -z "$PORT_CHANGED" ] || systemctl restart looper             # moves the panel to port 80
if [ "$MODE" = ap ]; then
    echo "Access point ready: network '$SSID', password '$PASS', panel http://${ADDR%/*}"
    echo "It stays on until you choose a Wi-Fi network in the panel (Network box)."
else
    echo "Access point installed but not active: the Pi keeps its Wi-Fi connection."
    echo "Switch it on in the panel (Network box), or run:  sudo AP_MODE=ap bash ap-setup.sh"
fi
echo "Log: journalctl -u looper-ap -f"
