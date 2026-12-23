#!/usr/bin/env bash
# Connect the Pi to Google Calendar through the Apps Script bridge (gcal/README.md).
# Run interactively in YOUR terminal (secrets never pass through logs/chat):
#   ssh -t pi@192.168.1.30 'bash ~/edge-assistant-rpi/scripts/setup_gcal.sh'
set -euo pipefail
REPO="${REPO:-/home/pi/edge-assistant-rpi}"
ENV="$REPO/.env"

SECRET="$(grep '^GCAL_SECRET=' "$ENV" | cut -d= -f2- || true)"
if [ -z "$SECRET" ]; then
  SECRET="$(openssl rand -hex 24)"
fi
echo "1) Di Apps Script: Project Settings > Script Properties > Add property"
echo "   Property: SECRET    Value (salin persis):"
echo
echo "   $SECRET"
echo
read -rp "2) Tempel Web app URL (https://script.google.com/macros/s/.../exec): " URL
case "$URL" in
  https://script.google.com/macros/s/*/exec) ;;
  *) echo "URL tidak valid (harus .../exec)"; exit 2 ;;
esac
{ grep -v -E '^GCAL_(URL|SECRET)=' "$ENV"; printf 'GCAL_URL=%s\nGCAL_SECRET=%s\n' "$URL" "$SECRET"; } > "$ENV.new"
chmod 600 "$ENV.new" && mv "$ENV.new" "$ENV"
unset SECRET
clear 2>/dev/null || true
echo "Tes koneksi..."
cd "$REPO"
if PYTHONDONTWRITEBYTECODE=1 python3 scripts/sync_ics.py --env-file .env --output var/calendar.json; then
  sudo systemctl restart edge-telegram.service
  echo "OK: Google Calendar tersambung. Bot memakai Google Calendar mulai sekarang."
else
  echo "Gagal: cek SECRET di Script Properties dan akses web app 'Anyone'."
  exit 1
fi
