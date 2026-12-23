#!/usr/bin/env python3
"""Escalation test for netwatch.sh with fake ip/ping/nmcli/systemctl (no real network)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "netwatch.sh"
FAKES = {
    "ip": 'echo "default via 192.168.1.1 dev wlan0"',
    "ping": '[ -f "$FAKE_DIR/online" ]',
    "nmcli": 'echo "nmcli $*" >> "$FAKE_DIR/calls"; [ "$1" = "-t" ] && echo "wlan0:disconnected"; true',
    "systemctl": 'echo "systemctl $*" >> "$FAKE_DIR/calls"',
    "vcgencmd": 'echo "throttled=0x50000"',
    "sleep": "true",
    "chown": "true",
}


class NetwatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        bin_dir = self.d / "bin"
        bin_dir.mkdir()
        for name, body in FAKES.items():
            f = bin_dir / name
            f.write_text(f"#!/bin/bash\n{body}\n")
            f.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_DIR": str(self.d),
                    "NETWATCH_STATE": str(self.d / "state"), "NETWATCH_LOG": str(self.d / "log"),
                    "NETWATCH_UPTIME": "7200"}

    def tearDown(self):
        self.tmp.cleanup()

    def run_once(self):
        subprocess.run(["bash", str(SCRIPT)], env=self.env, check=True, timeout=20)

    def calls(self):
        f = self.d / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def test_escalation_then_recovery(self):
        (self.d / "online").touch()
        self.run_once()
        self.assertEqual((self.d / "state").read_text().split(), ["0", "0"])
        self.assertFalse((self.d / "log").exists())  # healthy run writes nothing to SD
        (self.d / "online").unlink()
        for _ in range(3):
            self.run_once()
        self.assertEqual([c for c in self.calls() if not c.startswith("nmcli -t")], [
            "nmcli device connect wlan0", "nmcli radio wifi off", "nmcli radio wifi on",
            "systemctl restart NetworkManager"])
        (self.d / "online").touch()
        self.run_once()
        log = (self.d / "log").read_text()
        self.assertIn("recovered after", log)
        self.assertIn("throttled=0x50000", log)
        self.assertEqual((self.d / "state").read_text().split(), ["0", "0"])

    def test_reboot_only_after_long_outage_and_uptime(self):
        for _ in range(10):
            self.run_once()
        self.assertIn("systemctl reboot", self.calls())
        self.tearDown()
        self.setUp()
        self.env["NETWATCH_UPTIME"] = "600"  # just booted: never reboot-loop
        for _ in range(12):
            self.run_once()
        self.assertNotIn("systemctl reboot", self.calls())


if __name__ == "__main__":
    unittest.main()
