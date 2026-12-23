#!/usr/bin/env python3
"""Small self-check for notify.py (stdlib unittest)."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notify  # noqa: E402

ENV = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "12345"}


class NotifyTests(unittest.TestCase):
    def test_make_alert_fields_and_validation(self):
        payload = notify.make_alert(
            "pi3b", "warn", "disk", "root 87%", 900,
            now=datetime.fromisoformat("2026-12-23T08:05:00+07:00"),
        )
        self.assertEqual(payload["severity"], "warn")
        self.assertEqual(payload["cooldown_sec"], 900)
        self.assertEqual(payload["timestamp"], "2026-12-23T08:05:00+07:00")
        self.assertEqual(notify.format_message(payload), "[warn] disk: root 87%")

        crit = notify.make_alert("pi3b", "crit", "ram_swap", "oom risk", 900)
        self.assertEqual(crit["cooldown_sec"], 0)

        for bad in (
            dict(severity="warning"),
            dict(component="alarm"),
            dict(cooldown_sec=-1),
        ):
            args = dict(host="pi3b", severity="warn", component="disk",
                        message="x", cooldown_sec=60)
            args.update(bad)
            with self.assertRaises(ValueError):
                notify.make_alert(**args)

    def test_cooldown_per_key_and_crit_always_sends(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, ENV, clear=False), \
                mock.patch.object(notify, "send_telegram") as sender:
            warn = notify.make_alert("pi3b", "warn", "disk", "root 87%", 900)
            r1 = notify.send_alert(warn, state_dir=d)
            r2 = notify.send_alert(warn, state_dir=d)
            self.assertEqual((r1["status"], r2["status"]), ("sent", "suppressed"))
            self.assertEqual(sender.call_count, 1)
            self.assertEqual(sender.call_args.args[0], "[warn] disk: root 87%")
            self.assertEqual(sender.call_args.args[1], "fake-token")

            crit = notify.make_alert("pi3b", "crit", "disk", "root 99%", 900)
            self.assertEqual(notify.send_alert(crit, state_dir=d)["status"], "sent")
            self.assertEqual(notify.send_alert(crit, state_dir=d)["status"], "sent")
            self.assertEqual(sender.call_count, 3)

            other = notify.make_alert("pi3b", "warn", "tailscale", "down", 900)
            self.assertEqual(notify.send_alert(other, state_dir=d)["status"], "sent")
            self.assertEqual(sender.call_count, 4)

    def test_dry_run_no_send_no_state(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(notify, "send_telegram") as sender:
            payload = notify.make_alert("pi3b", "crit", "tts", "fallback", 0)
            result = notify.send_alert(payload, state_dir=d, dry_run=True)
            self.assertEqual(result["status"], "dry_run")
            self.assertEqual(result["text"], "[crit] tts: fallback")
            sender.assert_not_called()
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_cli_error_does_not_leak_token(self):
        with tempfile.TemporaryDirectory() as d:
            env_file = Path(d) / ".env"
            env_file.write_text(
                "TELEGRAM_BOT_TOKEN=SECRETTOKEN\nTELEGRAM_CHAT_ID=123\n"
            )
            state_dir = Path(d) / "state"
            err = urllib.error.HTTPError(
                f"https://api.telegram.org/botSECRETTOKEN/sendMessage",
                401, "Unauthorized", None, None,
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(notify, "send_telegram", side_effect=err), \
                    contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
                    os.environ.pop(key, None)
                rc = notify.main([
                    "--env-file", str(env_file),
                    "--state-dir", str(state_dir),
                    "--severity", "warn",
                    "--component", "ics_sync",
                    "--message", "sync failed",
                ])
            output = stdout.getvalue() + stderr.getvalue()
            self.assertEqual(rc, 1)
            self.assertNotIn("SECRETTOKEN", output)
            self.assertIn("HTTPError", stderr.getvalue())
            self.assertIn("HTTP 401", stderr.getvalue())
            self.assertFalse((state_dir / "alerts.json").exists())

    def test_cli_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=False), \
                    contextlib.redirect_stdout(stdout):
                for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
                    os.environ.pop(key, None)
                rc = notify.main([
                    "--env-file", str(Path(d) / "missing.env"),
                    "--state-dir", str(Path(d) / "state"),
                    "--host", "pi3b",
                    "--severity", "warn",
                    "--component", "systemd",
                    "--message", "unit failed",
                    "--cooldown-sec", "300",
                    "--dry-run",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(stdout.getvalue().strip(), "[warn] systemd: unit failed")
            self.assertFalse((Path(d) / "state").exists())


if __name__ == "__main__":
    unittest.main()
