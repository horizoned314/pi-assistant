#!/usr/bin/env python3
"""Bluetooth speaker mode: start/stop fixed systemd units (polkit-allowed for user pi)."""

from __future__ import annotations

import subprocess
from pathlib import Path

UNITS = {"on": "edge-bt.service", "pair": "edge-bt-pair.service"}
PAIRED_FILE = Path("/run/edge-assistant/bt_paired.txt")


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=20)


def _active(unit: str) -> bool:
    return _systemctl("is-active", "--quiet", unit).returncode == 0


def paired_names() -> list[str]:
    try:
        lines = PAIRED_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [line.split(" ", 1)[1] if " " in line else line for line in lines if line.strip()]


def command(op: str) -> str:
    if op == "status":
        state = "pairing" if _active(UNITS["pair"]) else "on" if _active(UNITS["on"]) else "off"
        names = paired_names()
        extra = f" Perangkat ter-pair: {', '.join(names)}." if names else ""
        return f"Bluetooth speaker: {state}.{extra}"
    if op == "off":
        for unit in (UNITS["pair"], UNITS["on"]):
            _systemctl("stop", unit)
        return "Bluetooth speaker dimatikan (adapter off)."
    unit = UNITS["pair"] if op == "pair" else UNITS["on"]
    proc = _systemctl("start", "--no-block", unit) if op == "pair" else _systemctl("start", unit)
    if proc.returncode != 0:
        return f"Gagal menyalakan Bluetooth ({(proc.stderr or '').strip()[:120] or proc.returncode})."
    if op == "pair":
        return ("Mode pairing 2 menit: di HP buka Bluetooth, pilih 'Edge Speaker'. "
                "Setelah itu cukup 'bluetooth on' untuk menyambung lagi.")
    return "Bluetooth speaker aktif: sambungkan HP yang sudah di-pair ke 'Edge Speaker'."
