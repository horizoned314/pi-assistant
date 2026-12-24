#!/usr/bin/env bash
# ufw: deny incoming, allow outgoing; open only what the edge assistant needs, only from the
# LAN subnet of wlan0 and the tailscale0 interface. Shows the rules before enabling and arms
# an automatic "ufw disable" in 5 min, cancelled only after SSH is confirmed working:
#   bash scripts/setup_firewall.sh            # enable + arm rollback
#   sudo systemctl stop edge-ufw-rollback.timer   # after a NEW ssh session works
# Rollback anytime: sudo ufw disable
set -euo pipefail
LAN="$(ip -4 route show dev wlan0 scope link | awk '{print $1; exit}')"
[ -n "$LAN" ] || { echo "no LAN subnet on wlan0" >&2; exit 2; }
sudo ufw default deny incoming >/dev/null
sudo ufw default allow outgoing >/dev/null
for port in 22/tcp 8883/tcp 53/tcp 53/udp 3000/tcp; do
  sudo ufw allow from "$LAN" to any port "${port%/*}" proto "${port#*/}" comment edge >/dev/null
  sudo ufw allow in on tailscale0 to any port "${port%/*}" proto "${port#*/}" comment edge >/dev/null
done
sudo ufw allow from "$LAN" to any port 5353 proto udp comment edge-mdns >/dev/null
sudo ufw allow from "$LAN" to any port 4070 proto tcp comment edge-spotify >/dev/null  # Spotify Connect (LAN only)
sudo ufw allow 41641/udp comment tailscale-direct >/dev/null
echo "== rules to be enabled (LAN $LAN + tailscale0):"
sudo ufw show added
if ! sudo ufw status | grep -q "Status: active"; then
  sudo systemd-run --on-active=300 --unit=edge-ufw-rollback --description="ufw safety rollback" \
    /usr/sbin/ufw disable >/dev/null
  sudo ufw --force enable
  echo "ufw enabled; safety rollback in 5 min unless: sudo systemctl stop edge-ufw-rollback.timer"
fi
