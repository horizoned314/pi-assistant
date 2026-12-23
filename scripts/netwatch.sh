#!/usr/bin/env bash
# Network watchdog (root, edge-netwatch.timer every 2 min). Pi 3B WiFi (brcmfmac) can hang
# after a brown-out and never reconnect. Escalates: reconnect -> WiFi radio cycle ->
# restart NetworkManager -> reboot after ~20 min down (only if up > 30 min: no boot loop).
# Events go to var/netwatch.log (written only on failure/recovery; journald is volatile).
set -u
STATE="${NETWATCH_STATE:-/run/edge-assistant/netwatch.state}"   # env overrides: tests only
LOG="${NETWATCH_LOG:-/home/pi/edge-assistant-rpi/var/netwatch.log}"
mkdir -p "$(dirname "$STATE")"

log() {
  printf '%s %s (throttled=%s wlan0=%s)\n' "$(date -Iseconds)" "$1" \
    "$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)" \
    "$(nmcli -t -f DEVICE,STATE dev 2>/dev/null | awk -F: '$1=="wlan0"{print $2}')" >> "$LOG"
  [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 65536 ] && tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  chown pi:pi "$LOG" 2>/dev/null || true
}

{ read -r FAILS FIRST < "$STATE"; } 2>/dev/null || { FAILS=0; FIRST=0; }
GW="$(ip route show default 2>/dev/null | awk '/default/ {print $3; exit}')"
if [ -n "$GW" ] && ping -c 2 -W 3 "$GW" >/dev/null 2>&1; then
  [ "$FAILS" -gt 0 ] && log "recovered after $(( $(date +%s) - FIRST ))s, $FAILS failed checks"
  echo "0 0" > "$STATE"
  exit 0
fi

FAILS=$((FAILS + 1))
[ "$FIRST" -eq 0 ] && FIRST="$(date +%s)"
echo "$FAILS $FIRST" > "$STATE"
UPTIME="${NETWATCH_UPTIME:-$(cut -d. -f1 /proc/uptime)}"
case "$FAILS" in
  1) log "gateway unreachable (gw=${GW:-none}): reconnect wlan0"; nmcli device connect wlan0 >/dev/null 2>&1 ;;
  2) log "still down: cycle WiFi radio"; nmcli radio wifi off; sleep 3; nmcli radio wifi on ;;
  3|6) log "still down: restart NetworkManager"; systemctl restart NetworkManager ;;
  *)
    if [ "$FAILS" -ge 10 ] && [ "$UPTIME" -gt 1800 ]; then
      log "down ~$(( ($(date +%s) - FIRST) / 60 )) min: reboot"
      echo "0 0" > "$STATE"
      systemctl reboot
    fi ;;
esac
