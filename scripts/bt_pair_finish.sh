#!/usr/bin/env bash
# Close the pairing window, trust every paired device (so it can reconnect without an
# agent) and publish the paired list for the bot (`bluetooth status`).
set -u
bluetoothctl discoverable off >/dev/null
bluetoothctl pairable off >/dev/null
OUT=/run/edge-assistant/bt_paired.txt
mkdir -p /run/edge-assistant
: > "$OUT.tmp"
while read -r _ mac name; do
  [[ "$mac" =~ ^([0-9A-F]{2}:){5}[0-9A-F]{2}$ ]] || continue
  bluetoothctl trust "$mac" >/dev/null
  printf '%s %s\n' "$mac" "${name:0:40}" >> "$OUT.tmp"
done < <(bluetoothctl devices Paired)
chown pi:pi "$OUT.tmp" 2>/dev/null || true
mv "$OUT.tmp" "$OUT"
