#!/usr/bin/env python3
"""Small self-check for healthcheck.py (stdlib unittest)."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import healthcheck  # noqa: E402

Usage = namedtuple("Usage", "total used free")

MEMINFO_OK = """MemTotal:        1024000 kB
MemFree:          600000 kB
MemAvailable:     800000 kB
Buffers:           10000 kB
Cached:           100000 kB
SwapTotal:        204800 kB
SwapFree:         204800 kB
"""


def meminfo_text(avail_kb: int, swap_used_kb: int = 0) -> str:
    return (
        "MemTotal: 1000000 kB\n"
        f"MemAvailable: {avail_kb} kB\n"
        "SwapTotal: 100000 kB\n"
        f"SwapFree: {100000 - swap_used_kb} kB\n"
    )


class HealthTests(unittest.TestCase):
    def test_disk_warn_and_crit(self):
        with mock.patch.object(
            healthcheck.shutil, "disk_usage",
            return_value=Usage(100 * 1024**3, 86 * 1024**3, 14 * 1024**3),
        ):
            alerts, metrics = [], {}
            healthcheck.check_disk(alerts, metrics, "pi3b", "/")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["severity"], "warn")
        self.assertEqual(alerts[0]["component"], "disk")
        self.assertEqual(alerts[0]["cooldown_sec"], 900)
        self.assertIn("86%", alerts[0]["message"])
        self.assertEqual(metrics["disk_pct"], 86.0)

        with mock.patch.object(
            healthcheck.shutil, "disk_usage",
            return_value=Usage(100 * 1024**3, 95 * 1024**3, 5 * 1024**3),
        ):
            alerts, metrics = [], {}
            healthcheck.check_disk(alerts, metrics, "pi3b", "/")
        self.assertEqual(alerts[0]["severity"], "crit")
        self.assertEqual(alerts[0]["cooldown_sec"], 0)

        with mock.patch.object(
            healthcheck.shutil, "disk_usage",
            return_value=Usage(100, 10, 90),
        ):
            alerts, _ = [], {}
            healthcheck.check_disk(alerts, _, "pi3b", "/")
        self.assertEqual(alerts, [])

    def test_ram_and_swap(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "meminfo"
            p.write_text(meminfo_text(avail_kb=140000, swap_used_kb=90000))
            alerts, metrics = [], {}
            healthcheck.check_ram_swap(alerts, metrics, "pi3b", p)
            self.assertEqual(len(alerts), 2)
            self.assertEqual({a["severity"] for a in alerts}, {"warn", "crit"})
            self.assertTrue(all(a["component"] == "ram_swap" for a in alerts))
            self.assertEqual(metrics["ram_pct"], 86.0)
            self.assertEqual(metrics["swap_pct"], 90.0)

            p.write_text(meminfo_text(avail_kb=40000, swap_used_kb=0))
            alerts, _ = [], {}
            healthcheck.check_ram_swap(alerts, _, "pi3b", p)
            ram = [a for a in alerts if "RAM" in a["message"]]
            self.assertEqual(ram[0]["severity"], "crit")
            self.assertEqual(ram[0]["cooldown_sec"], 0)

            p.write_text("SwapTotal: 0 kB\n")
            alerts, _ = [], {}
            healthcheck.check_ram_swap(alerts, _, "pi3b", p)
            self.assertEqual(alerts[0]["severity"], "crit")
            self.assertIn("MemTotal", alerts[0]["message"])

    def test_systemd_states_and_validation(self):
        def fake_run(cmd, **kwargs):
            if kwargs.get("shell"):
                raise AssertionError("shell=True is forbidden")
            if cmd[2] == "failed.service":
                return subprocess.CompletedProcess(cmd, 3, "failed\n", "")
            if cmd[2] == "down.timer":
                return subprocess.CompletedProcess(cmd, 3, "inactive\n", "")
            return subprocess.CompletedProcess(cmd, 0, "active\n", "")

        with mock.patch.object(healthcheck.subprocess, "run", side_effect=fake_run) as run:
            alerts, metrics = [], {}
            healthcheck.check_systemd(
                alerts, metrics, "pi3b",
                ["ok.timer", "failed.service", "down.timer", "bad; unit"],
            )
        self.assertEqual(run.call_count, 3)
        severities = {a["message"]: a["severity"] for a in alerts}
        self.assertEqual(severities["failed.service is failed"], "crit")
        self.assertEqual(severities["down.timer is inactive"], "warn")
        self.assertEqual(severities["ok.timer"] if "ok.timer" in severities else "",
                         "")
        self.assertEqual(metrics["systemd_ok.timer"], "active")
        self.assertEqual(metrics["systemd_failed.service"], "failed")
        self.assertTrue(any("invalid unit name" in a["message"] for a in alerts))

    def test_tailscale_states(self):
        with mock.patch.object(
            healthcheck.subprocess, "run", side_effect=FileNotFoundError
        ):
            alerts, _ = [], {}
            healthcheck.check_tailscale(alerts, _, "pi3b")
        self.assertEqual(alerts[0]["severity"], "warn")
        self.assertIn("not installed", alerts[0]["message"])

        with mock.patch.object(
            healthcheck.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0,
                '{"BackendState": "Running", "Self": {"Online": true}}', ""),
        ):
            alerts, metrics = [], {}
            healthcheck.check_tailscale(alerts, metrics, "pi3b")
        self.assertEqual(alerts, [])
        self.assertEqual(metrics["tailscale_state"], "Running")

        with mock.patch.object(
            healthcheck.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0,
                '{"BackendState": "Stopped"}', ""),
        ):
            alerts, _ = [], {}
            healthcheck.check_tailscale(alerts, _, "pi3b")
        self.assertEqual(alerts[0]["severity"], "warn")

        with mock.patch.object(
            healthcheck.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0,
                '{"BackendState": "Running", "Self": {"Online": false}}', ""),
        ):
            alerts, _ = [], {}
            healthcheck.check_tailscale(alerts, _, "pi3b")
        self.assertEqual(alerts[0]["severity"], "warn")
        self.assertIn("offline", alerts[0]["message"])

        with mock.patch.object(
            healthcheck.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 1, "", "boom"),
        ):
            alerts, _ = [], {}
            healthcheck.check_tailscale(alerts, _, "pi3b")
        self.assertEqual(alerts[0]["severity"], "warn")

    def test_run_checks(self):
        # Isolate from the real Pi firmware flags (covered by PowerTests).
        patcher = mock.patch.object(healthcheck, "check_power", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "meminfo"
            p.write_text(meminfo_text(800000, 0))
            with mock.patch.object(
                healthcheck.shutil, "disk_usage",
                return_value=Usage(100, 10, 90),
            ):
                alerts, metrics = healthcheck.run_checks(
                    host="pi3b",
                    env={"HEALTH_COOLDOWN_SEC": "300", "TAILSCALE_CHECK": "0"},
                    meminfo_path=p,
                )
        self.assertEqual(alerts, [])
        self.assertEqual(metrics, {"disk_pct": 10.0, "ram_pct": 20.0,
                                   "swap_pct": 0.0})

        with mock.patch.object(
            healthcheck.shutil, "disk_usage",
            return_value=Usage(100, 90, 10),
        ), tempfile.TemporaryDirectory() as d:
            p = Path(d) / "meminfo"
            p.write_text(meminfo_text(140000, 0))
            alerts, _ = healthcheck.run_checks(
                host="pi3b",
                env={"HEALTH_COOLDOWN_SEC": "300", "TAILSCALE_CHECK": "0"},
                meminfo_path=p,
            )
        self.assertEqual({a["severity"] for a in alerts}, {"warn"})
        self.assertEqual({a["cooldown_sec"] for a in alerts}, {300})

    def test_main_dry_run_and_send_failure(self):
        alert = notify_alert()
        with mock.patch.object(
            healthcheck, "run_checks", return_value=([alert], {"disk_pct": 90.0})
        ), contextlib.redirect_stdout(io.StringIO()) as out:
            rc = healthcheck.main([
                "--env-file", "/nonexistent/env", "--dry-run",
            ])
        self.assertEqual(rc, 0)
        self.assertIn("dry-run: [warn] disk: root usage 90%", out.getvalue())

        with tempfile.TemporaryDirectory() as d, mock.patch.object(
            healthcheck, "run_checks", return_value=([alert], {})
        ), mock.patch.object(
            healthcheck.alarm, "speak", side_effect=FileNotFoundError("espeak-ng")
        ), mock.patch.object(
            healthcheck.notify, "send_alert", side_effect=RuntimeError("secret-value")
        ), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            rc = healthcheck.main([
                "--env-file", "/nonexistent/env", "--state-dir", d,
            ])
        self.assertEqual(rc, 1)
        self.assertIn("RuntimeError", err.getvalue())
        self.assertNotIn("secret-value", err.getvalue())

    def test_main_tts_fallback_when_telegram_fails(self):
        alert = notify_alert()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(
            healthcheck, "run_checks", return_value=([alert], {})
        ), mock.patch.object(
            healthcheck.alarm, "speak"
        ) as speak, mock.patch.object(
            healthcheck.notify, "send_alert", side_effect=RuntimeError("down")
        ), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            rc = healthcheck.main([
                "--env-file", "/nonexistent/env", "--state-dir", d,
            ])
            self.assertTrue((Path(d) / "alerts.json").exists())
        self.assertEqual(rc, 0)
        speak.assert_called_once()
        self.assertIn("tts=ok telegram=failed", out.getvalue())


def notify_alert():
    import notify
    return notify.make_alert("pi3b", "warn", "disk", "root usage 90%", 300)



class PowerTests(unittest.TestCase):
    def run_flags(self, out):
        alerts, metrics = [], {}
        with mock.patch.object(healthcheck.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, out, "")):
            healthcheck.check_power(alerts, metrics, "pi")
        return alerts, metrics

    def test_flags(self):
        self.assertEqual(self.run_flags("throttled=0x0\n"), ([], {"throttled": "0x0"}))
        alerts, _ = self.run_flags("throttled=0x50005\n")
        self.assertIn("sekarang", alerts[0]["message"])
        alerts, _ = self.run_flags("throttled=0x50000\n")
        self.assertEqual((alerts[0]["component"], alerts[0]["cooldown_sec"]), ("power", 86400))
        self.assertEqual(self.run_flags("garbage"), ([], {}))

    def test_pi_health_command(self):
        import command_handler
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            healthcheck, "run_checks",
            return_value=([{"severity": "crit", "component": "systemd", "message": "edge-voice.service failed"}],
                          {"disk_pct": 14.0, "ram_pct": 25.0, "swap_pct": 0.0, "throttled": "0x0"}),
        ):
            out = command_handler.handle_text("status pi", env={"NOTIFY_STATE_DIR": tmp})
        self.assertIn("1 MASALAH", out)
        self.assertIn("edge-voice.service failed", out)

    def test_pi_health_routing_word_order(self):
        import command_parser as cp
        for text in ("status pi", "pi status", "STATUS PI", "Pi Status?", "cek status pi",
                     "pi health", "health pi", "status assistant", "pi healthcheck",
                     "status pi assistant", "cek pi", "kesehatan pi", "status health pi",
                     "  pi   status ! ", "/status pi"):
            self.assertEqual(cp.parse_command(text, env={})["action"], "pi_health", text)
        # Neighbours keep their own routes.
        self.assertEqual(cp.parse_command("status pomodoro", env={})["op"], "status")
        self.assertEqual(cp.parse_command("laptop status", env={})["device"], "laptop")
        self.assertEqual(cp.parse_command("pi volume 50", env={})["action"], "volume")

    def test_pi_health_button_and_failure(self):
        import buttons
        import command_handler
        with tempfile.TemporaryDirectory() as tmp:
            env = {"NOTIFY_STATE_DIR": tmp}
            with mock.patch.object(healthcheck, "run_checks", return_value=([], {"disk_pct": 14.0})):
                out = command_handler.handle_text("pi status", env=env)
            self.assertIn("SEHAT", out)
            btn = out.buttons["inline_keyboard"][0][0]["callback_data"]
            with mock.patch.object(healthcheck, "run_checks", side_effect=RuntimeError("boom")):
                again = command_handler.handle_button(buttons.consume(env, btn), env)
            self.assertIn("GAGAL dicek (RuntimeError)", again)
            self.assertIsNotNone(again.buttons)

    def test_run_checks_isolates_broken_probe(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(healthcheck, "check_power", side_effect=ValueError("bad")), \
                mock.patch.object(healthcheck, "check_tailscale"):
            meminfo = Path(tmp) / "meminfo"
            meminfo.write_text("MemTotal: 1000 kB\nMemAvailable: 800 kB\n")
            alerts, metrics = healthcheck.run_checks(host="pi", env={"DISK_WARN_PCT": "100", "DISK_CRIT_PCT": "100"},
                                                     meminfo_path=meminfo,
                                                     disk_path=tmp)
        self.assertEqual(metrics["power_error"], "ValueError")
        self.assertIn("ram_pct", metrics)
        self.assertIn("disk_pct", metrics)
        self.assertEqual([a["component"] for a in alerts], ["power"])


if __name__ == "__main__":
    unittest.main()