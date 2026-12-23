#!/usr/bin/env python3
"""Small self-check for alarm.py (stdlib unittest)."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402

ENV = {"TZ": "UTC", "TTS_SPEED": "140", "TTS_AMPLITUDE": "120"}


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def make_calendar(path: Path, events: list[dict]) -> None:
    path.write_text(json.dumps({"synced_at": iso(datetime.now(timezone.utc)),
                                "source_hash": "x", "events": events}))


class AlarmTests(unittest.TestCase):
    def test_find_due_stages(self):
        now = 1_800_000_000.0
        start = datetime.fromtimestamp(now, timezone.utc)
        events = [
            {   # lead stage due now (15 min before, now 5 min in)
                "uid": "lead", "title": "Standup",
                "start": iso(start + timedelta(minutes=10)),
                "end": iso(start + timedelta(minutes=40)),
                "alarm_lead_minutes": 15,
            },
            {   # due stage for ongoing event
                "uid": "due", "title": "Deep work",
                "start": iso(start - timedelta(minutes=2)),
                "end": iso(start + timedelta(minutes=30)),
                "alarm_lead_minutes": 15,
            },
            {   # past event ignored
                "uid": "past", "title": "Old",
                "start": iso(start - timedelta(hours=2)),
                "end": iso(start - timedelta(hours=1)),
                "alarm_lead_minutes": 15,
            },
            {   # lead=0: only due stage
                "uid": "zero", "title": "Now",
                "start": iso(start - timedelta(seconds=5)),
                "end": iso(start + timedelta(minutes=10)),
                "alarm_lead_minutes": 0,
            },
        ]
        due = alarm.find_due(events, now, 600)
        keys = [item["key"] for item in due]
        self.assertIn("lead|lead|" + iso(start + timedelta(minutes=10)), keys)
        self.assertIn("due|due|" + iso(start - timedelta(minutes=2)), keys)
        self.assertIn("zero|due|" + iso(start - timedelta(seconds=5)), keys)
        self.assertFalse(any(k.startswith("past|") for k in keys))
        self.assertFalse(any("zero|lead" in k for k in keys))
        for item in due:
            if item["uid"] == "lead":
                self.assertEqual(item["stage"], "lead")
            if item["uid"] == "due":
                self.assertEqual(item["stage"], "due")

    def test_build_message(self):
        start = datetime(2026, 12, 23, 9, 0, tzinfo=timezone(timedelta(hours=7)))
        event = {"title": "Standup"}
        self.assertEqual(
            alarm.build_message(event, "lead", start, 15),
            "Pengingat: Standup mulai pukul 09:00, 15 menit lagi",
        )
        self.assertEqual(
            alarm.build_message(event, "due", start, 15),
            "Sekarang: Standup (pukul 09:00)",
        )

    def test_speak_command_uses_list_no_shell(self):
        cfg = {"enabled": True, "bin": "espeak-ng", "voice": "id",
               "speed": 140, "amplitude": 120, "timeout": 15.0}
        with mock.patch.object(alarm.subprocess, "run") as run:
            alarm.speak("halo", "lead", cfg)
        self.assertEqual(run.call_count, 1)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd, ["espeak-ng", "-v", "id", "-s", "140",
                               "-a", "120", "halo"])
        self.assertNotIn("shell", run.call_args.kwargs)

        with mock.patch.object(alarm.subprocess, "run") as run:
            alarm.speak("halo", "due", cfg)
        self.assertEqual(run.call_count, 2)
        cmd = run.call_args.args[0]
        self.assertIn("150", cmd)
        self.assertIn("180", cmd)

    def _calendar(self, d: str, now: float, uid="evt"):
        path = Path(d) / "calendar.json"
        start = datetime.fromtimestamp(now, timezone.utc)
        make_calendar(path, [{
            "uid": uid, "title": "Standup",
            "start": iso(start - timedelta(seconds=5)),
            "end": iso(start + timedelta(minutes=30)),
            "alarm_lead_minutes": 0,
        }])
        return path

    def test_tts_failure_falls_back_to_telegram_and_marks_state(self):
        with tempfile.TemporaryDirectory() as d:
            now = 1_800_000_000.0
            cal = self._calendar(d, now)
            state = Path(d) / "state"
            with mock.patch.object(alarm, "speak", side_effect=FileNotFoundError), \
                    mock.patch.object(
                        alarm.notify, "send_alert",
                        return_value={"status": "sent", "text": "x"},
                    ) as send, \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                rc = alarm.run_alarm(cal, state, "pi3b", env=ENV, now_ts=now)
            self.assertEqual(rc, 0)
            self.assertEqual(send.call_count, 1)
            payload = send.call_args.args[0]
            self.assertEqual(payload["component"], "tts")
            self.assertEqual(payload["severity"], "warn")
            self.assertEqual(payload["cooldown_sec"], 0)
            self.assertIn("TTS gagal: FileNotFoundError", payload["message"])
            self.assertIn("tts failed: FileNotFoundError", err.getvalue())
            self.assertIn("telegram=sent", out.getvalue())
            self.assertTrue((state / "alarms.json").exists())

            with mock.patch.object(alarm, "speak") as speak, \
                    mock.patch.object(alarm.notify, "send_alert") as send2, \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = alarm.run_alarm(cal, state, "pi3b", env=ENV, now_ts=now)
            self.assertEqual(rc, 0)
            speak.assert_not_called()
            send2.assert_not_called()

    def test_both_fail_not_marked(self):
        with tempfile.TemporaryDirectory() as d:
            now = 1_800_000_000.0
            cal = self._calendar(d, now)
            state = Path(d) / "state"
            with mock.patch.object(alarm, "speak", side_effect=OSError), \
                    mock.patch.object(
                        alarm.notify, "send_alert",
                        side_effect=RuntimeError("secret-value"),
                    ), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                rc = alarm.run_alarm(cal, state, "pi3b", env=ENV, now_ts=now)
            self.assertEqual(rc, 1)
            self.assertNotIn("secret-value", err.getvalue())
            self.assertIn("RuntimeError", err.getvalue())
            self.assertFalse((state / "alarms.json").exists())

    def test_success_and_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            now = 1_800_000_000.0
            cal = self._calendar(d, now)
            state = Path(d) / "state"
            with mock.patch.object(alarm, "speak") as speak, \
                    mock.patch.object(
                        alarm.notify, "send_alert",
                        return_value={"status": "sent", "text": "x"},
                    ) as send, \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = alarm.run_alarm(cal, state, "pi3b", dry_run=True,
                                     env=ENV, now_ts=now)
            self.assertEqual(rc, 0)
            speak.assert_not_called()
            send.assert_not_called()
            self.assertFalse(state.exists())

            with mock.patch.object(alarm, "speak") as speak, \
                    mock.patch.object(
                        alarm.notify, "send_alert",
                        return_value={"status": "sent", "text": "x"},
                    ), contextlib.redirect_stdout(io.StringIO()) as out:
                rc = alarm.run_alarm(cal, state, "pi3b", env=ENV, now_ts=now)
            self.assertEqual(rc, 0)
            speak.assert_called_once()
            self.assertIn("tts=ok telegram=sent", out.getvalue())

    def test_tts_disabled_still_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            now = 1_800_000_000.0
            cal = self._calendar(d, now)
            env = dict(ENV)
            env["TTS_ENABLED"] = "0"
            with mock.patch.object(alarm, "speak") as speak, \
                    mock.patch.object(
                        alarm.notify, "send_alert",
                        return_value={"status": "sent", "text": "x"},
                    ) as send, \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = alarm.run_alarm(cal, Path(d) / "state", "pi3b",
                                     env=env, now_ts=now)
            self.assertEqual(rc, 0)
            speak.assert_not_called()
            self.assertEqual(send.call_count, 1)
            self.assertIn("TTS gagal: disabled", send.call_args.args[0]["message"])

    def test_missing_calendar(self):
        with tempfile.TemporaryDirectory() as d, \
                contextlib.redirect_stderr(io.StringIO()):
            rc = alarm.run_alarm(Path(d) / "nope.json", Path(d) / "state",
                                 env=ENV, now_ts=1.0)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
