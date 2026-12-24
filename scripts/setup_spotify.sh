#!/usr/bin/env bash
# Spotify Connect speaker "Pi Assistant" (raspotify = librespot, ~13 MB RAM) on the 3.5mm output.
# Needs Spotify Premium; the phone must be on the same LAN (mDNS discovery).
#   bash scripts/setup_spotify.sh
# Rollback: sudo apt-get purge raspotify && sudo rm /etc/apt/sources.list.d/raspotify.list \
#   /etc/systemd/system/raspotify.service.d/edge.conf && sudo ufw delete allow from <LAN> to any port 4070 proto tcp
set -euo pipefail
KEY=/usr/share/keyrings/raspotify_key.asc
sudo curl -sSfL https://dtcooper.github.io/raspotify/key.asc -o "$KEY"
sudo chmod 644 "$KEY"
echo "deb [signed-by=$KEY] https://dtcooper.github.io/raspotify raspotify main" |
  sudo tee /etc/apt/sources.list.d/raspotify.list >/dev/null
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq raspotify
CONF=/etc/raspotify/conf
set_conf() {  # KEY VALUE: uncomment/replace one line of the raspotify conf
  sudo sed -i -E "/^#?$1=/d" "$CONF"
  echo "$1=$2" | sudo tee -a "$CONF" >/dev/null
}
set_conf LIBRESPOT_NAME '"Pi Assistant"'
set_conf LIBRESPOT_DEVICE_TYPE speaker
set_conf LIBRESPOT_ZEROCONF_PORT 4070          # fixed port so ufw can allow it (LAN only)
set_conf LIBRESPOT_DISABLE_AUDIO_CACHE ''      # no audio cache on the SD card
# softvol (default): phone volume never touches the ALSA mixer, so the wake alarm stays at 100%.
sudo mkdir -p /etc/systemd/system/raspotify.service.d
printf '[Service]\nMemoryMax=96M\nNice=5\n' | sudo tee /etc/systemd/system/raspotify.service.d/edge.conf >/dev/null
LAN="$(ip -4 route show dev wlan0 scope link | awk '{print $1; exit}')"
if sudo ufw status | grep -q "Status: active" && [ -n "$LAN" ]; then
  sudo ufw allow from "$LAN" to any port 4070 proto tcp comment edge-spotify >/dev/null
fi
sudo systemctl daemon-reload
sudo systemctl enable --now raspotify >/dev/null
sudo systemctl restart raspotify
systemctl is-active raspotify
