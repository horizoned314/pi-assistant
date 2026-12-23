#!/usr/bin/env bash
# Create (or rotate) MQTT credentials for one device and write its agent config.
#   bash scripts/mqtt_add_device.sh <name> [broker-host]
# Writes var/agents/<name>.json (chmod 600) containing the password; nothing secret
# is printed. Copy it to the device together with var/mqtt-ca.crt, e.g.:
#   scp pi@<pi>:edge-assistant-rpi/var/agents/<name>.json ~/.config/edge-agent/config.json
set -euo pipefail

REPO="${REPO:-/home/pi/edge-assistant-rpi}"
NAME="${1:-}"
if ! [[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{0,23}$ ]] || [ "$NAME" = edge ]; then
  echo "usage: $0 <name: a-z 0-9 -, max 24, not 'edge'> [broker-host]" >&2
  exit 2
fi
BROKER="${2:-$(tailscale ip -4 2>/dev/null | head -n1 || true)}"
BROKER="${BROKER:-$(hostname -I | awk '{print $1}')}"

PW="$(openssl rand -hex 24)"
sudo mosquitto_passwd -b /etc/mosquitto/edge.passwd "$NAME" "$PW"
sudo chown mosquitto:mosquitto /etc/mosquitto/edge.passwd && sudo chmod 0600 /etc/mosquitto/edge.passwd
sudo systemctl reload mosquitto 2>/dev/null || sudo systemctl restart mosquitto

install -d -m 0700 "$REPO/var/agents"
OUT="$REPO/var/agents/$NAME.json"
umask 077
python3 - "$OUT" "$NAME" "$BROKER" "$(hostname)" "$PW" <<'PY'
import json, sys
out, name, host, server_name, pw = sys.argv[1:]
json.dump({
    "name": name, "host": host, "port": 8883, "server_name": server_name,
    "username": name, "password": pw, "ca_file": "mqtt-ca.crt",
    "actions": ["notify", "lock", "sleep", "mute", "volume", "open", "status", "open_study"],
    "urls": {"youtube": "https://www.youtube.com", "kalender": "https://calendar.google.com"},
}, open(out, "w"), indent=2)
PY
unset PW
echo "device '$NAME' ready: config $OUT (broker $BROKER:8883), CA $REPO/var/mqtt-ca.crt"
