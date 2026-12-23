#!/usr/bin/env bash
# Measure SD card writes over a window: bash scripts/sd_writes.sh [minutes, default 10]
# Reads /sys/block/mmcblk0/stat field 7 (sectors written, 512 B each). Read-only.
set -euo pipefail
MIN="${1:-10}"
[[ "$MIN" =~ ^[0-9]+$ ]] && [ "$MIN" -ge 1 ] || { echo "usage: $0 [minutes>=1]" >&2; exit 2; }
sectors() { awk '{print $7}' /sys/block/mmcblk0/stat; }
A=$(sectors); sleep $((MIN * 60)); B=$(sectors)
KB=$(( (B - A) * 512 / 1024 ))
echo "SD writes: ${KB} KB in ${MIN} min (~$(( KB * 1440 / MIN / 1024 )) MB/day)"
