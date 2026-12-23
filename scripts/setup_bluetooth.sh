#!/usr/bin/env bash
# Bluetooth speaker mode setup (idempotent). Run as user pi: bash scripts/setup_bluetooth.sh
# - bluez-alsa A2DP sink plays phone audio on the 3.5mm speaker.
# - Adapter OFF by default (AutoEnable=false): Pi 3B WiFi and BT share one chip.
# - polkit lets user pi start/stop ONLY edge-bt.service / edge-bt-pair.service.
set -euo pipefail
REPO="${REPO:-/home/pi/edge-assistant-rpi}"

sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq bluez-alsa-utils bluez-tools >/dev/null

CONF=/etc/bluetooth/main.conf
sudo sed -i -E 's/^#?\s*AutoEnable\s*=.*/AutoEnable=false/' "$CONF"
grep -q '^AutoEnable=false' "$CONF" || printf '\n[Policy]\nAutoEnable=false\n' | sudo tee -a "$CONF" >/dev/null
# Major class audio/video, minor loudspeaker: phones list the Pi as a speaker.
sudo sed -i -E 's/^#?\s*Class\s*=.*/Class = 0x200414/' "$CONF"

sudo tee /etc/polkit-1/rules.d/50-edge-bt.rules >/dev/null <<'RULES'
polkit.addRule(function(action, subject) {
  if (action.id == "org.freedesktop.systemd1.manage-units" && subject.user == "pi") {
    var unit = action.lookup("unit"), verb = action.lookup("verb");
    if ((unit == "edge-bt.service" || unit == "edge-bt-pair.service") &&
        (verb == "start" || verb == "stop" || verb == "restart")) {
      return polkit.Result.YES;
    }
  }
});
RULES

sudo cp "$REPO/systemd/edge-bt.service" "$REPO/systemd/edge-bt-pair.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart bluetooth.service
sudo systemctl stop edge-bt-pair.service edge-bt.service 2>/dev/null || true
sudo bluetoothctl power off >/dev/null || true
echo "bluetooth speaker mode ready (adapter off)"
