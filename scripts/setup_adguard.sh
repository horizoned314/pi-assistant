#!/usr/bin/env bash
# AdGuard Home (arm64) in light mode. Idempotent. Run as user pi:  bash scripts/setup_adguard.sh
# - Official release, SHA-256 verified; systemd service AdGuardHome.service.
# - Web UI :3000 and DNS :53 on all interfaces; ufw (setup_firewall.sh) limits them to LAN/Tailscale.
# - Query log in RAM only (no SD writes), 24 h; stats 24 h. Admin password -> .env (never printed).
# - Does NOT change the Pi's own DNS (/etc/resolv.conf stays with Tailscale MagicDNS).
# Rollback: sudo /opt/AdGuardHome/AdGuardHome -s uninstall && sudo rm -rf /opt/AdGuardHome
set -euo pipefail
REPO="${REPO:-/home/pi/edge-assistant-rpi}"
DIR=/opt/AdGuardHome
if [ ! -x "$DIR/AdGuardHome" ]; then
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT; cd "$TMP"
  REL=https://github.com/AdguardTeam/AdGuardHome/releases/latest/download
  curl -4 -fsSL -o AdGuardHome_linux_arm64.tar.gz "$REL/AdGuardHome_linux_arm64.tar.gz"
  curl -4 -fsSL -o checksums.txt "$REL/checksums.txt"
  # Lines look like "<sha256>  ./AdGuardHome_linux_arm64.tar.gz".
  grep -E "[[:space:]](\./)?AdGuardHome_linux_arm64\.tar\.gz$" checksums.txt | sha256sum -c -
  tar xzf AdGuardHome_linux_arm64.tar.gz
  sudo mv AdGuardHome "$DIR"
  sudo "$DIR/AdGuardHome" -s install >/dev/null
  sleep 3
fi
if ! grep -q '^ADGUARD_PASSWORD=.' "$REPO/.env"; then
  PW="$(openssl rand -hex 12)"
  { grep -v -E '^ADGUARD_(USER|PASSWORD)=' "$REPO/.env"; printf 'ADGUARD_USER=admin\nADGUARD_PASSWORD=%s\n' "$PW"; } > "$REPO/.env.new"
  chmod 600 "$REPO/.env.new" && mv "$REPO/.env.new" "$REPO/.env"
  unset PW
fi
PW="$(grep '^ADGUARD_PASSWORD=' "$REPO/.env" | cut -d= -f2-)"
AUTH="$(mktemp)"; chmod 600 "$AUTH"; printf 'user = "admin:%s"\n' "$PW" > "$AUTH"
api() { curl -fsS -K "$AUTH" -H 'Content-Type: application/json' "$@"; }
if curl -fsS http://127.0.0.1:3000/control/install/get_addresses >/dev/null 2>&1; then
  BODY="$(printf '{"web":{"ip":"0.0.0.0","port":3000},"dns":{"ip":"0.0.0.0","port":53},"username":"admin","password":"%s"}' "$PW")"
  printf '%s' "$BODY" | curl -fsS -H 'Content-Type: application/json' --data-binary @- \
    http://127.0.0.1:3000/control/install/configure >/dev/null
  echo "adguard: initial setup done"
  sleep 5
fi
unset PW
api -X PUT --data '{"enabled":true,"interval":86400000,"anonymize_client_ip":false,"ignored":[]}' \
  http://127.0.0.1:3000/control/querylog/config/update >/dev/null
api -X PUT --data '{"enabled":true,"interval":86400000,"ignored":[]}' \
  http://127.0.0.1:3000/control/stats/config/update >/dev/null
# Keep the query log in memory only (the API has no switch for file writes).
if sudo grep -q 'file_enabled: true' "$DIR/AdGuardHome.yaml"; then
  sudo systemctl stop AdGuardHome
  sudo sed -i 's/file_enabled: true/file_enabled: false/' "$DIR/AdGuardHome.yaml"
  sudo systemctl start AdGuardHome
  sleep 3
fi
api http://127.0.0.1:3000/control/status | python3 -c "import json,sys; d=json.load(sys.stdin); print('adguard', d['version'], 'running', d['running'], 'dns_port', d['dns_port'])"
rm -f "$AUTH"
